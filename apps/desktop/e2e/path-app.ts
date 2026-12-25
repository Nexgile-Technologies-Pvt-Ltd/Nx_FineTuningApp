/**
 * The screens with an engine of their own, for tests that go from a file to a trained model.
 *
 * `path_engine.py` starts the engine. It is the real one, with made-up models and a made-up
 * training program.
 */
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { createServer as createWebServer } from 'vite';

const HERE = import.meta.dirname;

export interface PathApp {
  /** With a slash at the end. */
  url: string;
  stop: () => Promise<void>;
}

async function freePort(): Promise<number> {
  const probe = createServer();
  await new Promise<void>((ready) => probe.listen(0, '127.0.0.1', ready));
  const address = probe.address();
  await new Promise((closed) => probe.close(closed));
  if (address === null || typeof address === 'string') throw new Error('no port');
  return address.port;
}

export async function startPathApp(): Promise<PathApp> {
  const folder = mkdtempSync(join(tmpdir(), 'nx path é '));
  // `uv run nx e2e` puts the Python of the engine first on the path.
  const engine = spawn('python', [join(HERE, 'path_engine.py')], {
    stdio: ['pipe', 'pipe', 'inherit'],
  });
  const stopEngine = async () => {
    engine.stdin.end(); // asks for a clean stop
    if (engine.exitCode === null) await new Promise((ended) => engine.once('exit', ended));
    rmSync(folder, { recursive: true, force: true, maxRetries: 5 });
  };
  let about: { url: string; token: string } | null = null;
  for await (const line of createInterface({ input: engine.stdout })) {
    about = JSON.parse(line);
    break;
  }
  if (!about) {
    await stopEngine();
    throw new Error('The engine did not start. The reason is above.');
  }
  const port = await freePort();
  const headers = { Authorization: `Bearer ${about.token}` };
  const web = await createWebServer({
    configFile: resolve(HERE, '../vite.web.config.ts'),
    cacheDir: join(folder, 'vite'),
    logLevel: 'error',
    server: { port, proxy: { '/api': { target: about.url, headers } } },
  });
  await web.listen();
  return {
    url: `http://127.0.0.1:${port}/`,
    stop: async () => {
      await web.close();
      await stopEngine();
    },
  };
}
