import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, URL } from 'node:url';
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';

const APP_SHELL_ROUTES = [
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

function sisaPrecacheManifestPlugin(): Plugin {
  return {
    name: 'sisa-precache-manifest',
    apply: 'build',
    writeBundle(options, bundle) {
      const outDir = options.dir ? path.resolve(options.dir) : path.resolve('dist');
      const swPath = path.join(outDir, 'sw.js');
      if (!fs.existsSync(swPath)) {
        return;
      }

      const emittedAssets = Object.keys(bundle)
        .filter((fileName) => !fileName.endsWith('.map') && fileName !== 'sw.js')
        .map((fileName) => (fileName.startsWith('/') ? fileName : `/${fileName}`));

      const precacheUrls = Array.from(new Set([...APP_SHELL_ROUTES, ...emittedAssets])).sort();
      const manifestHash = crypto
        .createHash('sha256')
        .update(JSON.stringify(precacheUrls))
        .digest('hex')
        .slice(0, 8);

      const originalSw = fs.readFileSync(swPath, 'utf8');
      const updatedSw = originalSw
        .replace(
          /const CACHE_VERSION = ['"][^'"]+['"];/,
          `const CACHE_VERSION = 'sisa-${manifestHash}';`,
        )
        .replace(
          /const PRECACHE_URLS = \[[\s\S]*?\];/,
          `const PRECACHE_URLS = ${JSON.stringify(precacheUrls, null, 2)};`,
        );

      fs.writeFileSync(swPath, updatedSw, 'utf8');
    },
  };
}

// --- Proxy Target Resolution ---
// Unset defaults to http://127.0.0.1:8000 for dev & preview; explicit '' or 'off' disables both with {}
const rawProxyTarget = process.env.VITE_API_PROXY_TARGET;
const trimmedProxyTarget = rawProxyTarget?.trim();
const isProxyDisabled =
  rawProxyTarget !== undefined &&
  (trimmedProxyTarget === '' || trimmedProxyTarget?.toLowerCase() === 'off');
const apiProxyTarget = isProxyDisabled
  ? null
  : trimmedProxyTarget || 'http://127.0.0.1:8000';
const apiProxyConfig = apiProxyTarget
  ? {
      '/v1': { target: apiProxyTarget, changeOrigin: true },
      '/healthz': { target: apiProxyTarget, changeOrigin: true },
    }
  : {};

/**
 * When VITE_API_PROXY_TARGET is explicitly disabled (offline Playwright preview),
 * serve 200 text/html for /healthz so vite preview matches static SPA hosting
 * (returning mode: 'static_html' without 404/502 console errors).
 */
function sisaOfflinePreviewHealthzPlugin(enabled: boolean): Plugin {
  return {
    name: 'sisa-offline-preview-healthz',
    configurePreviewServer(server) {
      if (!enabled) return;
      server.middlewares.use('/healthz', (_req, res) => {
        res.statusCode = 200;
        res.setHeader('Content-Type', 'text/html; charset=utf-8');
        res.end('<!doctype html><html><body>Sisa Static Preview</body></html>');
      });
    },
  };
}

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    sisaPrecacheManifestPlugin(),
    sisaOfflinePreviewHealthzPlugin(isProxyDisabled),
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: apiProxyConfig,
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
    // Always set explicit object ({} when disabled) so Vite 8 never falls back to server.proxy unexpectedly
    proxy: apiProxyConfig,
  },
});
