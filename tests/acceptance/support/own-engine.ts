/**
 * For a scenario that needs its own stand-ins inside the engine. A Python file in its folder starts
 * the engine and prints `{"url": …, "token": …}` as its first line. It may take orders: one line
 * in, one line out. It stops when its input ends. The screens are the same as in every other
 * scenario, and talk to this engine.
 *
 *   export const test = withEngine(new URL('engine.py', import.meta.url), { models: 'planned' });
 */
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { test as base } from './app';

export interface OwnEngine {
  url: string;
  token: string;
  /** Sends one line to the Python file, and waits until it has followed it. */
  order: (line: string) => Promise<void>;
}

/** `standIns` goes into the result: what was not real, and how it was played. */
export function withEngine(file: URL, standIns: Readonly<Record<string, string>>) {
  return base.extend<{ named: undefined }, { own: OwnEngine }>({
    own: [
      // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
      async ({}, use) => {
        // `run.py` says which Python has the engine.
        const python = process.env.NX_PYTHON ?? 'python';
        const child = spawn(python, [fileURLToPath(file)], { stdio: ['pipe', 'pipe', 'inherit'] });
        const ended = new Promise((done) => child.once('exit', done));
        const lines = createInterface(child.stdout)[Symbol.asyncIterator]();
        const next = async () => {
          const line = (await Promise.race([lines.next(), ended])) as { value?: string } | null;
          if (!line?.value) throw new Error('The engine of this scenario ended. The log says why.');
          return line.value;
        };
        const { url, token } = JSON.parse(await next()) as { url: string; token: string };
        process.env.NX_ENGINE_URL = url; // Read by the fixtures in `app.ts`.
        process.env.NX_ENGINE_TOKEN = token;
        await use({
          url,
          token,
          order: async (line) => {
            child.stdin.write(`${line}\n`);
            await next();
          },
        });
        child.stdin.end();
        await ended;
      },
      { scope: 'worker', auto: true },
    ],

    // In the desktop window, the main process has read the address above. The server of the browser
    // screens was already running, so their requests change their way here.
    screens: async ({ screens, own }, use) => {
      if (process.env.NX_E2E_WINDOW !== '1') {
        await screens.route('**/api/v1/**', (route) => {
          const { pathname, search } = new URL(route.request().url());
          return route.continue({
            url: `${own.url}${pathname}${search}`,
            headers: { ...route.request().headers(), authorization: `Bearer ${own.token}` },
          });
        });
        await screens.reload();
      }
      await use(screens);
    },

    named: [
      async ({ evidence }, use) => {
        for (const [what, why] of Object.entries(standIns)) evidence.standIn(what, why);
        await use(undefined);
      },
      { auto: true },
    ],
  });
}
