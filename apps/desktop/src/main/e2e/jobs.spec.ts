/// <reference lib="dom" />
/** What happens to jobs without a window. The jobs are made up, the app is real. */
import { type ChildProcess, spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { ElectronApplication, Page } from '@playwright/test';
import electron from 'electron';

import {
  answerQuestions,
  expect,
  isRunning,
  launchArguments,
  launchEnvironment,
  readLines,
  type RunningApp,
  test,
} from './app';

interface MadeUpJob {
  id: string;
  title?: string;
  state?: string;
  can_pause?: boolean;
  reason?: string;
}

const setJob = (page: Page, job: MadeUpJob) =>
  page.evaluate(
    (json) => window.nx.api.request({ method: 'POST', path: '/api/v1/fake/job', json }),
    {
      title: 'Sample: Train Claims',
      ...job,
    },
  );

const pages = (app: ElectronApplication) =>
  app.windows().map((page) => new URL(page.url()).pathname);
const bigWindow = (app: ElectronApplication) =>
  app.windows().find((page) => new URL(page.url()).pathname === '/');
const smallWindow = async (app: ElectronApplication): Promise<Page> => {
  await expect.poll(() => pages(app)).toContain('/_shell/jobs.html');
  return app.windows().find((page) => page.url().includes('/_shell/jobs.html')) as Page;
};
const calls = (folder: string) => {
  const file = path.join(folder, 'job-calls.txt');
  return existsSync(file) ? readLines(file) : [];
};
/** Closes the window as a click on its corner does. */
const closeWindow = (app: ElectronApplication) =>
  app.evaluate(({ BrowserWindow }) => {
    for (const window of BrowserWindow.getAllWindows()) if (window.isVisible()) window.close();
  });
const secondStart = (folder: string, ...more: string[]) =>
  spawn(electron as unknown as string, [...launchArguments(folder), ...more], {
    env: launchEnvironment(),
  });
const ended = (child: ChildProcess) =>
  new Promise<number | null>((resolve) => child.once('exit', resolve));

/** An app with one job that works, and that knows about it. */
async function withJob(launch: () => Promise<RunningApp>, job: MadeUpJob = { id: 'one' }) {
  const running = await launch();
  await setJob(running.page, job);
  // The app looks once a second.
  await running.page.waitForTimeout(1500);
  return running;
}

test('a job goes on when the window closes, and the window shows it again', async ({ launch }) => {
  const { app, dataFolder } = await withJob(launch);
  await closeWindow(app);
  const small = await smallWindow(app);
  await expect(small.getByRole('link', { name: 'Sample: Train Claims' })).toBeVisible();
  const percent = async () => Number.parseInt(await small.locator('.fixed').innerText(), 10);
  const before = await percent();
  await expect.poll(percent).toBeGreaterThan(before);
  expect(bigWindow(app)).toBeUndefined();

  // The user starts the app again from the menu of the system.
  await ended(secondStart(dataFolder));
  await expect.poll(() => bigWindow(app)).toBeDefined();
  await expect.poll(() => pages(app)).toEqual(['/']);
  const page = bigWindow(app) as Page;
  expect(await page.evaluate(() => window.nx.background.away())).toMatch(/^\d{4}-/);
  await page.evaluate(() => window.nx.background.seen());
  expect(await page.evaluate(() => window.nx.background.away())).toBeNull();
  const answer = await page.evaluate(async () => {
    const { body } = await window.nx.api.request({ path: '/api/v1/core/jobs/one' });
    return JSON.parse(new TextDecoder().decode(body));
  });
  expect(answer.state).toBe('running');
  expect(Number(answer.done)).toBeGreaterThan(before * 10);
});

test('the small window opens a job in the big one', async ({ launch }) => {
  const { app } = await withJob(launch);
  await closeWindow(app);
  await (await smallWindow(app)).getByRole('link', { name: 'Sample: Train Claims' }).click();
  await expect.poll(() => bigWindow(app)?.url()).toBe('nx-app://app/#/?job=one');
  await expect.poll(() => pages(app)).toEqual(['/']);
});

test('without work, the app ends with its window', async ({ launch }) => {
  const { app } = await withJob(launch, { id: 'one', state: 'paused' });
  const end = ended(app.process());
  await closeWindow(app).catch(() => {});
  expect(await end).toBe(0);
});

test('at quitting, the app asks once, and keeps running', async ({ launch }) => {
  const { app } = await withJob(launch);
  const seen = await answerQuestions(app, 0);
  await app.evaluate((electron) => {
    electron.app.quit();
    electron.app.quit();
  });
  await smallWindow(app);
  expect(await seen()).toEqual(['asked: “Sample: Train Claims” is still working.']);
});

test('a paused job goes on at the next start', async ({ launch }) => {
  const first = await withJob(launch);
  await answerQuestions(first.app, 1);
  const end = ended(first.app.process());
  await first.app.evaluate(({ app }) => app.quit()).catch(() => {});
  expect(await end).toBe(0);
  expect(calls(first.dataFolder)).toEqual(['pause one']);
  expect(existsSync(path.join(first.dataFolder, 'stopped-cleanly.txt'))).toBe(true);

  await launch({ dataFolder: first.dataFolder });
  await expect.poll(() => calls(first.dataFolder)).toEqual(['pause one', 'resume one']);
});

test('a job can be stopped for good', async ({ launch }) => {
  const { app, dataFolder } = await withJob(launch, { id: 'one', can_pause: false });
  await answerQuestions(app, 2);
  const end = ended(app.process());
  await app.evaluate(({ app: it }) => it.quit()).catch(() => {});
  expect(await end).toBe(0);
  expect(calls(dataFolder)).toEqual(['cancel one']);
});

test('when the session ends, jobs pause without a question', async ({ launch }) => {
  test.skip(
    process.platform === 'win32',
    'Windows has no signals. There it is a message to the window',
  );
  const { app, dataFolder } = await withJob(launch);
  const seen = await answerQuestions(app, 0);
  expect(await seen()).toEqual([]);
  const child = app.process();
  const end = ended(child);
  child.kill('SIGTERM');
  expect(await end).toBe(0);
  expect(calls(dataFolder)).toEqual(['pause one']);
  const settings = readFileSync(path.join(dataFolder, 'desktop', 'settings.json'), 'utf8');
  expect(JSON.parse(settings).goOn).toEqual(['one']);
  const [engine] = readLines(path.join(dataFolder, 'starts.txt'));
  expect(isRunning(Number(engine))).toBe(false);
});

test('at login, the app stays only when there is work', async ({ launch }) => {
  const folder = mkdtempSync(path.join(tmpdir(), 'nx login '));
  const idle = secondStart(folder, '--background');
  expect(await ended(idle)).toBe(0);

  const { app } = await withJob(() => launch({ dataFolder: folder }));
  await answerQuestions(app, 1);
  const end = ended(app.process());
  await app.evaluate(({ app: it }) => it.quit()).catch(() => {});
  await end;
  const atLogin = secondStart(folder, '--background');
  await expect.poll(() => calls(folder)).toEqual(['pause one', 'resume one']);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  expect(atLogin.exitCode).toBeNull();
  const end2 = ended(atLogin);
  atLogin.kill('SIGTERM');
  await end2;
});
