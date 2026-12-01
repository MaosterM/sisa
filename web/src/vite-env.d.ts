/// <reference types="vite/client" />

// Vite environment variable augmentations for Sisa /web API configuration
interface ImportMetaEnv {
  readonly VITE_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
