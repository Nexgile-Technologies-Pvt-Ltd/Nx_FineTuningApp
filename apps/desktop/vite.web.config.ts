/**
 * The screens in an ordinary browser, for `nx dev --web` and for browser tests.
 * Development only: this server adds the engine's token to each request, as the main process does in the app.
 */
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const engine = process.env.NX_ENGINE_URL ?? 'http://127.0.0.1:1';
const token = process.env.NX_ENGINE_TOKEN ?? '';

const proxy = { '/api': { target: engine, headers: { Authorization: `Bearer ${token}` } } };

export default defineConfig({
  root: fileURLToPath(new URL('./src/renderer', import.meta.url)),
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: Number(process.env.NX_WEB_PORT ?? 5180),
    strictPort: true,
    proxy,
  },
  build: { outDir: fileURLToPath(new URL('./out/web', import.meta.url)), emptyOutDir: true },
});
