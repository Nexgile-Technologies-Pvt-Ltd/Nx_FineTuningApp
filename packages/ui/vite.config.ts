import { fileURLToPath } from 'node:url';

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// The gallery is the root of the dev server. The components are plain TypeScript
// sources, so the desktop app compiles them itself and this package has no build step.
export default defineConfig({
  root: fileURLToPath(new URL('./gallery', import.meta.url)),
  plugins: [react()],
  build: { outDir: '../dist/gallery', emptyOutDir: true },
  server: { host: '127.0.0.1', port: 5199, strictPort: true },
  preview: { host: '127.0.0.1', port: 5199, strictPort: true },
});
