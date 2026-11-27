import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from '@tanstack/react-router';
import { createSisaQueryClient } from '@/lib/queries';
import { router } from '@/router';
import '@/index.css';

if (
  typeof window !== 'undefined' &&
  'serviceWorker' in navigator &&
  import.meta.env.PROD
) {
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {
    // Ignore SW registration failure in restricted environments
  });
}

const queryClient = createSisaQueryClient();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
