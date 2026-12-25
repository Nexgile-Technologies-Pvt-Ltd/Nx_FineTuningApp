/// <reference lib="dom" />
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { expect, isRunning, launchArguments, launchEnvironment, readLines, test } from './app';

const pids = (dataFolder: string): number[] =>
  readLines(path.join(dataFolder, 'starts.txt')).map(Number);

test('the screens recover without a restart of the app when the engine is killed', async ({
  launch,
}) => {
  const { page, dataFolder } = await launch();
  await page.evaluate(() => history.pushState(null, '', '/jobs/3'));
  await page.evaluate(() => {
    const seen: string[] = [];
    Object.assign(window, { seen });
    window.nx.events.subscribe({ topics: ['jobs'] }, (event) => seen.push(String(event.data)));
  });
  process.kill(pids(dataFolder)[0]!, 'SIGKILL');
  await expect(page.locator('#engine')).toHaveText('restarting');
  await expect(page.locator('#engine')).toHaveText('ready');
  expect(page.url()).toBe('nx-app://app/jobs/3');

  await expect
    .poll(() =>
      page.evaluate(async () => {
        await window.nx.api.request({
          method: 'POST',
          path: '/api/v1/fake/publish',
          json: { topic: 'jobs.progress', data: 'half' },
        });
        return (window as unknown as { seen: string[] }).seen.includes('half');
      }),
    )
    .toBe(true);
  expect(pids(dataFolder)).toHaveLength(2);
});

test('no engine is left after the app quits, and it stops cleanly', async ({ launch }) => {
  const { app, dataFolder } = await launch({ behaviour: 'slow-stop' });
  const [pid] = pids(dataFolder);
  expect(isRunning(pid!)).toBe(true);
  await app.close();
  expect(readFileSync(path.join(dataFolder, 'stopped-cleanly.txt'), 'utf8')).toBe(String(pid));
  expect(isRunning(pid!)).toBe(false);
});

test('no engine is left when the app itself is killed', async () => {
  const dataFolder = mkdtempSync(path.join(tmpdir(), 'nx-killed-'));
  const electron = (await import('electron')).default as unknown as string;
  const app = spawn(electron, launchArguments(dataFolder), {
    env: launchEnvironment(),
    stdio: 'ignore',
  });
  await expect.poll(() => existsSync(path.join(dataFolder, 'starts.txt'))).toBe(true);
  await expect
    .poll(() => readFileSync(path.join(dataFolder, 'logs', 'desktop.log'), 'utf8'))
    .toContain('is ready');
  const [pid] = pids(dataFolder);
  app.kill('SIGKILL');
  await expect.poll(() => isRunning(pid!)).toBe(false);
  expect(readFileSync(path.join(dataFolder, 'stopped-cleanly.txt'), 'utf8')).toBe(String(pid));
});

test('"Something is wrong" appears after 3 failed starts, and "Try again" works', async ({
  launch,
}) => {
  const { page, dataFolder } = await launch({ behaviour: 'exits', waitForScreen: false });
  await expect(page.getByRole('heading', { name: 'Something is wrong' })).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.getByRole('alert')).toContainText('stopped with code 7');
  await expect(page.locator('#code')).toHaveText('engine_stopped');
  await expect(page.getByRole('button', { name: 'Try again' })).toBeFocused();
  expect(pids(dataFolder)).toHaveLength(3);
  await page.keyboard.press('Enter');
  await expect.poll(() => pids(dataFolder).length).toBeGreaterThan(3);
});

test('a blocked engine is explained with the file and the steps', async ({ launch }) => {
  const program = path.join(tmpdir(), 'nx no such folder', 'python.exe');
  const { page } = await launch({
    env: { NX_ENGINE_COMMAND: JSON.stringify([program]) },
    waitForScreen: false,
  });
  await expect(page.getByRole('alert')).toContainText(program, { timeout: 15_000 });
  await expect(page.getByRole('listitem').first()).toContainText('quarantine');
});

test('a slow start shows progress and keeps the window alive', async ({ launch }) => {
  test.setTimeout(60_000);
  const { page } = await launch({ behaviour: 'slow-start', waitForScreen: false });
  await expect(page.getByRole('heading', { name: 'Starting' })).toBeVisible();
  await expect(page.getByRole('status')).toHaveText('Made-up step 3');
  await expect(page.locator('#slow')).toBeHidden();
  await expect(page.locator('#slow')).toBeVisible({ timeout: 12_000 });
  expect(await page.evaluate(() => 1 + 1)).toBe(2);
  await page.waitForURL('nx-app://app/');
});

test('local traffic does not use the proxy of the company', async ({ launch }) => {
  // Nothing listens on port 1, so one request through this proxy would fail.
  const proxy = 'http://127.0.0.1:1';
  const { page } = await launch({
    env: {
      HTTP_PROXY: proxy,
      http_proxy: proxy,
      HTTPS_PROXY: proxy,
      ALL_PROXY: proxy,
      NO_PROXY: '',
      no_proxy: '',
      NODE_USE_ENV_PROXY: '1',
    },
  });
  const status = await page.evaluate(async () => {
    const response = await window.nx.api.request({ path: '/api/v1/fake/echo' });
    return response.status;
  });
  expect(status).toBe(200);
});
