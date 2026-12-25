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
  timeout: 30_000,
  fullyParallel: true,
  workers: 3,
  reporter: 'list',
});
