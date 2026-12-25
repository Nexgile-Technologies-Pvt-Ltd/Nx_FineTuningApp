/// <reference lib="dom" />
/** Jobs of the real engine, with the real screens: what is left after a power cut, a sleep and a normal stop. */
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { Page } from '@playwright/test';

import { answerQuestions, appFolder, expect, isRunning, readLines, test } from './app';

const venv = path.join(appFolder, '..', '..', '.venv');
const python = path.join(
  venv,
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']),
);
let place: string;
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx jobs '));
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

const options = () => ({
  dataFolder: path.join(place, 'data'),
  env: {
    NX_ENGINE_COMMAND: JSON.stringify([
      python,
      path.join(appFolder, 'src', 'main', 'e2e', 'engine_with_jobs.py'),
    ]),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_ENABLE_MODULES: 'security',
    NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
  },
});

interface Job {
  state: string;
  done: string;
}
const job = (page: Page) =>
  page.evaluate(async () => {
    const { body } = await window.nx.api.request({
      path: '/api/v1/core/jobs',
      query: { kind: 'test.count' },
    });
    return JSON.parse(new TextDecoder().decode(body)).items?.[0];
  }) as Promise<Job | undefined>;
const done = async (page: Page) => Number((await job(page))?.done ?? 0);

async function start(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Create workspace' }).click();
  await page.getByRole('button', { name: 'Start working' }).click();
  await expect.poll(() => done(page), { timeout: 15_000 }).toBeGreaterThan(10);
}

const enginePid = (): number => {
  const log = readLines(path.join(place, 'data', 'logs', 'desktop.log'));
  return Number(log.map((line) => /ready \(process (\d+)\)/.exec(line)?.[1]).findLast(Boolean));
};

test('after a power cut, the app offers to go on and shows the time that is lost', async ({
  launch,
}) => {
  test.slow();
  const first = await launch(options());
  await start(first.page);
  const before = await done(first.page);
  const engine = enginePid();
  first.app.process().kill('SIGKILL');
  process.kill(engine, 'SIGKILL');
  await expect.poll(() => isRunning(engine)).toBe(false);

  const { page } = await launch(options());
  const dialog = page.getByRole('dialog', { name: 'Some work was interrupted' });
  await expect(dialog).toContainText('Less than 2 minutes of work since the last saved point');
  const saved = await job(page);
  expect(saved?.state).toBe('paused');
  expect(Number(saved?.done)).toBeGreaterThanOrEqual(before - 1);
  await page.screenshot({ path: test.info().outputPath('interrupted.png') });
  await dialog.getByRole('button', { name: 'Go on from the last saved point' }).click();
  await expect(dialog).toBeHidden();
  await expect.poll(() => done(page), { timeout: 15_000 }).toBeGreaterThan(Number(saved?.done));
});

test('after a sleep of the whole app, a job goes on', async ({ launch }) => {
  test.skip(process.platform === 'win32', 'Windows has no signal that stops a process for a while');
  const { page } = await launch(options());
  await start(page);
  const before = await done(page);
  const engine = enginePid();
  // The job has a process group of its own, and waits for the engine meanwhile.
  process.kill(engine, 'SIGSTOP');
  await page.waitForTimeout(8000);
  process.kill(engine, 'SIGCONT');
  await expect.poll(() => done(page), { timeout: 15_000 }).toBeGreaterThan(before + 5);
  expect(enginePid()).toBe(engine);
});

test('pause at quitting, and go on at the next start', async ({ launch }) => {
  test.slow();
  const { app, page } = await launch(options());
  await start(page);
  await answerQuestions(app, 1);
  const end = new Promise((resolve) => app.process().once('exit', resolve));
  const before = await done(page);
  await app.evaluate(({ app: it }) => it.quit()).catch(() => {});
  expect(await end).toBe(0);

  const second = await launch(options());
  await expect(second.page.getByRole('button', { name: 'Jobs: 1 active' })).toBeVisible();
  await expect(second.page.getByRole('dialog')).toHaveCount(0);
  await expect.poll(() => done(second.page), { timeout: 15_000 }).toBeGreaterThan(before + 3);
});
