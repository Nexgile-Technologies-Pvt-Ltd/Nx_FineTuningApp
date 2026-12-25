/**
 * Tests of the desktop app itself, with made-up screens and a made-up engine:
 *
 *   pnpm --dir apps/desktop exec electron-vite build
 *   pnpm --dir apps/desktop exec playwright test -c src/main/e2e
 */
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.ts',
  outputDir: '../../../test-results/shell',
  timeout: 40_000,
  // The engine needs a few seconds to open a workspace, more so when three of them start at once.
  expect: { timeout: 10_000 },
  fullyParallel: true,
  workers: 3,
  reporter: 'list',
});
