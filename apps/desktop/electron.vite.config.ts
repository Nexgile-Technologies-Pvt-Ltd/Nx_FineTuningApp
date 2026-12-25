import react from '@vitejs/plugin-react';
import { defineConfig } from 'electron-vite';

// The workspace packages are TypeScript source, so they are bundled instead of loaded at run time.
const bundled = ['@nexgile/api-client', '@nexgile/ui'];

export default defineConfig({
  main: { build: { externalizeDeps: { exclude: bundled } } },
  // A sandboxed preload script has to be a single CommonJS file.
  preload: { build: { rollupOptions: { output: { format: 'cjs', entryFileNames: 'index.cjs' } } } },
  renderer: { plugins: [react()] },
});
