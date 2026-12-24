import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from '@tanstack/react-router';
import { registerLoginNavigator, setRegisteredQueryClient } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { router } from '@/router';
import '@/index.css';

// --- Section 1: Service Worker Registration (Production Only) ---

if (
  typeof window !== 'undefined' &&
  'serviceWorker' in navigator &&
  import.meta.env.PROD
) {
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {
    // Ignore SW registration failure in restricted environments
  });
}

// --- Section 2: Query Client & Auth Navigation Wiring ---

export const appQueryClient = createSisaQueryClient();
setRegisteredQueryClient(appQueryClient);
registerLoginNavigator((options) => {
  void router.navigate({
    to: '/login',
    search: options?.reauth ? { reauth: 1 } : {},
  });
});

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={appQueryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
