import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from './support/playwright.mjs';

const url = `http://127.0.0.1:${process.env.NX_WEB_PORT}`;
const root = fileURLToPath(new URL('../..', import.meta.url));

/** `run.py` starts the engine and sets the variables used here. */
export default defineConfig({
  testDir: '.',
  testMatch: '**/*.scenario.ts',
  // Playwright empties this folder first, so each scenario has one of its own.
  outputDir: `${root}/.nx/acceptance/files/${process.env.NX_SCENARIO ?? ''}`,
  timeout: 5 * 60_000,
  expect: { timeout: 15_000 },
  // The tests of one scenario share a workspace and follow each other, as a user's steps do.
  workers: 1,
  fullyParallel: false,
  forbidOnly: true,
  reporter: [['list'], ['./support/reporter.ts']],
  use: { trace: 'retain-on-failure', screenshot: 'only-on-failure' },
  projects: [
    process.env.NX_E2E_WINDOW === '1'
      ? { name: 'window' }
      : {
          name: 'browser',
          use: {
            ...devices['Desktop Chrome'],
            baseURL: url,
            launchOptions: { executablePath: process.env.NX_CHROMIUM || undefined },
          },
        },
  ],
  webServer:
    process.env.NX_E2E_WINDOW === '1'
      ? undefined
      : {
          // The built screens, as in the app. It gives the engine's token to each request.
          command: `pnpm exec vite preview --config vite.web.config.ts --host 127.0.0.1 --port ${process.env.NX_WEB_PORT} --strictPort`,
          cwd: `${root}/apps/desktop`,
          url,
          reuseExistingServer: false,
        },
});
