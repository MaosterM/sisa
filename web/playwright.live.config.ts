// Live full-stack browser Playwright configuration isolated from the 81 offline tests
import { defineConfig } from '@playwright/test';

// Target Docker Compose web URL when provided, otherwise preview locally on port 4174
const LIVE_BASE_URL = process.env.LIVE_BASE_URL;
const LIVE_PORT = Number(process.env.LIVE_WEB_PORT || 4174);
const FALLBACK_BASE_URL = `http://127.0.0.1:${LIVE_PORT}`;

export default defineConfig({
  // Discover only live full-stack browser specs so offline ./e2e/specs stay untouched
  testDir: './e2e/live/specs',
  // Serialize execution to prevent cross-test races against shared MongoDB/Redis state
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [
    ['list'],
    ['html', { outputFolder: 'playwright-report-live', open: 'never' }],
  ],
  outputDir: 'test-results-live',
  timeout: 60_000,
  expect: { timeout: 15_000 },

  // Browser context defaults matching Malaysian Kopitiam operational locale & SW support
  use: {
    baseURL: LIVE_BASE_URL || FALLBACK_BASE_URL,
    serviceWorkers: 'allow',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
    timezoneId: 'Asia/Kuala_Lumpur',
    locale: 'en-MY',
  },

  // Start production preview server only when LIVE_BASE_URL is not supplied externally
  ...(LIVE_BASE_URL
    ? {}
    : {
        webServer: {
          command: `npm run build && npx vite preview --host 127.0.0.1 --port ${LIVE_PORT} --strictPort`,
          url: FALLBACK_BASE_URL,
          reuseExistingServer: !process.env.CI,
          timeout: 120_000,
          env: {
            ...process.env,
            VITE_API_URL: process.env.VITE_API_URL || 'http://127.0.0.1:8000',
          },
        },
      }),

  // Desktop HQ and touch-enabled Tablet Supervisor viewports
  projects: [
    {
      name: 'live-desktop-hq',
      use: {
        viewport: { width: 1280, height: 800 },
        hasTouch: false,
      },
    },
    {
      name: 'live-tablet-supervisor',
      use: {
        viewport: { width: 768, height: 1024 },
        hasTouch: true,
        isMobile: false,
      },
      testMatch: /01-api-wiring-sw-fallback|04-live-pairwise-workflows/,
    },
  ],
});
