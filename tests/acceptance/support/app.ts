/**
 * What every acceptance scenario needs. Import `test` and `expect` from here:
 *
 *   import { expect, test } from '../support/app';
 *
 *   test('scenario 9: the honest no', async ({ screens, goTo, evidence }) => {
 *     await goTo('/fit');
 *     ...
 *   });
 *
 * README.md in the folder above says how to run it.
 */
import { type ChildProcess, spawnSync } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createClient, type EngineClient } from '../../../packages/api-client/src/index';
import { type Evidence, evidenceFor } from './evidence';
import { _electron, test as base, type Page } from './playwright.mjs';

export { unwrap } from '../../../packages/api-client/src/index';
export { expect } from './playwright.mjs';

const WINDOW = process.env.NX_E2E_WINDOW === '1';
const APP = fileURLToPath(new URL('../../../apps/desktop', import.meta.url));

export interface Acceptance {
  /** The screens of the app: the desktop window with `--window`, otherwise a browser. */
  screens: Page;
  /** Opens a screen by its path, such as `goTo('/fit?line=…')`. Works in the window too. */
  goTo: (path: string) => Promise<void>;
  /**
   * The engine's API, for what a test has to prepare or to look up. What the scenario is
   * about goes through `screens`, because that is what a user does.
   */
  engine: EngineClient;
  /** Notes for the result: stand-ins, and what was not run. */
  evidence: Evidence;
}

/** One window for all tests of a scenario, as a user has it. Null in a browser. */
interface Shared {
  desktop: Page | null;
}

export const test = base.extend<Acceptance, Shared>({
  // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
  engine: async ({}, use) => {
    const url = needed('NX_ENGINE_URL');
    const token = needed('NX_ENGINE_TOKEN');
    await use(
      createClient((request) => {
        request.headers.set('Authorization', `Bearer ${token}`);
        return fetch(request);
      }, url),
    );
  },

  evidence: [
    async ({ engine }, use, info) => {
      await use(evidenceFor(info));
      if (info.status === 'skipped') return;
      // A module that is not ready is played by a stand-in with made-up data. The result says so.
      const { data } = await engine.GET('/api/v1/core/status');
      const names = data?.sample_data_from ?? [];
      if (names.length > 0) {
        evidenceFor(info).standIn(names.join(', '), 'not ready, so the data is made up');
      }
    },
    { auto: true },
  ],

  desktop: [
    // biome-ignore lint/correctness/noEmptyPattern: Playwright reads the names of the fixtures from this pattern.
    async ({}, use) => {
      if (!WINDOW) return use(null);
      // Chromium refuses to run its sandbox as root, which is what many containers use.
      const sandbox = process.getuid?.() !== 0;
      // Settings of its own, so that the app does not remember the window of an earlier run.
      const settings = await mkdtemp(path.join(tmpdir(), 'nx-window-'));
      const app = await _electron.launch({
        args: [...(sandbox ? [] : ['--no-sandbox']), APP, `--data-dir=${settings}`],
        chromiumSandbox: sandbox,
      });
      await use(await app.firstWindow());
      // Not `close`: with a job at work the app asks what to do, and stays in the background.
      const ended = app.waitForEvent('close');
      end(app.process());
      await ended;
      await rm(settings, { recursive: true, force: true, maxRetries: 5 });
    },
    { scope: 'worker' },
  ],

  screens: WINDOW
    ? async ({ desktop }, use) => {
        if (!desktop) throw new Error('The desktop window did not start.');
        await desktop.evaluate(() => {
          window.location.hash = '/';
        });
        await desktop.reload();
        await use(desktop);
      }
    : async ({ page }, use) => {
        await page.goto('/');
        await use(page);
      },

  goTo: async ({ screens }, use) => {
    await use(async (path) => {
      await screens.evaluate((hash) => {
        window.location.hash = hash;
      }, path);
    });
  },
});

/** Windows leaves the programs that the app has started, and they keep its output open. So all of them end. */
function end(app: ChildProcess): void {
  if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(app.pid), '/T', '/F']);
  else app.kill('SIGKILL');
}

function needed(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is missing. Start the scenarios with tests/acceptance/run.py.`);
  }
  return value;
}
