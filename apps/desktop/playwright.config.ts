import { defineConfig, devices } from '@playwright/test';

const url = `http://127.0.0.1:${process.env.NX_WEB_PORT}`;
const executablePath = process.env.NX_CHROMIUM || undefined;
const window = process.env.NX_E2E_WINDOW === '1';

/** `uv run nx e2e` starts the engine and sets the variables used here. */
export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  timeout: 60_000,
  reporter: 'list',
  projects: [
    {
      name: 'browser',
      testMatch: '*.browser.ts',
      use: { ...devices['Desktop Chrome'], baseURL: url, launchOptions: { executablePath } },
    },
    ...(window ? [{ name: 'window', testMatch: '*.window.ts' }] : []),
  ],
  webServer: { command: 'pnpm run dev:web', url, reuseExistingServer: false },
});
