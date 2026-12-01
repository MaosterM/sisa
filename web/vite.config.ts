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
  '/today',
  '/onboarding',
  '/forecasts',
  '/waste',
  '/model-lab',
  '/settings',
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

// Target backend API for Vite dev proxy and opt-in preview proxy
const apiProxyTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://127.0.0.1:8000';
const previewProxyTarget = process.env.VITE_API_PROXY_TARGET?.trim();

export default defineConfig({
  plugins: [react(), tailwindcss(), sisaPrecacheManifestPlugin()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/v1': { target: apiProxyTarget, changeOrigin: true },
      '/healthz': { target: apiProxyTarget, changeOrigin: true },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
    // Enable preview proxy only when explicitly configured so offline Playwright preview stays error-free
    ...(previewProxyTarget
      ? {
          proxy: {
            '/v1': { target: previewProxyTarget, changeOrigin: true },
            '/healthz': { target: previewProxyTarget, changeOrigin: true },
          },
        }
      : {}),
  },
});
