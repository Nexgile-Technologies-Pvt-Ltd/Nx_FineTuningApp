import { once } from 'node:events';
import { createServer } from 'node:net';
import react from '@vitejs/plugin-react';
import { defineConfig, type UserConfig } from 'electron-vite';

// The workspace packages are TypeScript source, so they are bundled instead of loaded at run time.
const bundled = ['@nexgile/api-client', '@nexgile/ui'];

// An address instead of `localhost`, which stands for two. Node.js gives the first of two only 250 ms, and a main
// process that is busy while it starts misses that. The window then stays empty (docs/decisions/E01.1.md).
const host = '127.0.0.1';

export default defineConfig(async ({ command }): Promise<UserConfig> => {
  // The page comes from `nx-app://app`, so its address does not say where the server for live reload is.
  const port = command === 'serve' ? await freePort() : 0;
  return {
    main: { build: { externalizeDeps: { exclude: bundled } } },
    // A sandboxed preload script has to be a single CommonJS file.
    preload: {
      build: { rollupOptions: { output: { format: 'cjs', entryFileNames: 'index.cjs' } } },
    },
    renderer: {
      plugins: [react()],
      server: { host, port, strictPort: true, hmr: { host, clientPort: port } },
    },
  };
});

async function freePort(): Promise<number> {
  const server = createServer().listen(0, host);
  await once(server, 'listening');
  const address = server.address();
  server.close();
  if (address === null || typeof address === 'string') throw new Error('No free port was found.');
  return address.port;
}
