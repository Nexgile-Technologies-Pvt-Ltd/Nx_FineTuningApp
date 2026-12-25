/// <reference lib="dom" />
/**
 * Training goes on without a window (#38, and a corner case of scenario 4, #207). The app, its screens and the queue of
 * the graphics card are real. The card and the training program are made up, see `engine_with_training.py`.
 */
import { execFileSync, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { ElectronApplication, Page } from '@playwright/test';
import electron from 'electron';

import {
  answerQuestions,
  appFolder,
  createFirst,
  expect,
  launchArguments,
  launchEnvironment,
  python,
  test,
} from './app';
import { ask } from './sample-work';

/** From the sample data of `projects` and `datasets`. */
const PROJECT = '01900000-0000-7000-8000-000000000001';
const LINE = '01900000-0000-7000-8000-000000000011';
const MODELS = ['sample/tiny-one', 'sample/tiny-two', 'sample/tiny-three'];

const pageAt = (app: ElectronApplication, pathname: string) =>
  app.windows().find((page) => new URL(page.url()).pathname === pathname);
const waitForPage = async (app: ElectronApplication, pathname: string): Promise<Page> => {
  await expect.poll(() => pageAt(app, pathname) !== undefined).toBe(true);
  return pageAt(app, pathname) as Page;
};
const closeWindow = (app: ElectronApplication) =>
  app.evaluate(({ BrowserWindow }) => {
    for (const window of BrowserWindow.getAllWindows()) if (window.isVisible()) window.close();
  });
const ended = (app: ElectronApplication) =>
  new Promise((resolve) => app.process().once('exit', resolve));

/** Starts three runs that wait for the same card, and returns the ID of the launch. */
async function train(page: Page): Promise<string> {
  const place = { project_id: PROJECT, line_id: LINE };
  const options = await ask(page, { path: '/api/v1/training/options', query: place });
  const data = options.datasets.find(
    (one: { blocked_reason: string | null; kinds: string[] }) =>
      one.blocked_reason === null && one.kinds.includes('chat'),
  );
  const choices = {
    ...place,
    name: 'Claims',
    candidates: MODELS.map((model_id) => ({ model_id })),
    stages: [{ dataset_version_id: data.version_id }],
    target_id: options.targets[0].id,
  };
  const post = (address: string, json: unknown) =>
    ask(page, { method: 'POST', path: `/api/v1/training/${address}`, json });
  const plan = await post('plan', choices);
  expect(plan.candidates.flatMap((one: { problems: unknown[] }) => one.problems)).toEqual([]);
  const confirmed = plan.candidates.map((one: { digest: string }) => one.digest);
  return (await post('launches', { choices, confirmed })).id;
}

/** The training programs that work in this folder. */
const trainingPrograms = (folder: string): string[] =>
  execFileSync(python, ['-c', PROCESSES, folder]).toString().split('\n').filter(Boolean);
const PROCESSES = `import os, psutil, sys
for process in psutil.process_iter(['cmdline']):
    line = ' '.join(process.info['cmdline'] or [])
    if 'worker.py --run-dir' in line and sys.argv[1] in line and process.pid != os.getpid():
        print(process.pid)`;

const statesOf = async (page: Page, launch: string): Promise<string[]> =>
  (await ask(page, { path: `/api/v1/training/launches/${launch}` })).runs.map(
    (run: { state: string }) => run.state,
  );

test('three runs go on without a window, and after a pause at quitting', async ({ launch }) => {
  test.slow();
  const secrets = mkdtempSync(path.join(tmpdir(), 'nx-secrets-'));
  const env = {
    NX_ENGINE_COMMAND: JSON.stringify([
      python,
      path.join(appFolder, 'src', 'main', 'e2e', 'engine_with_training.py'),
    ]),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_TEST_SECRET_STORE: `file:${path.join(secrets, 'secrets.json')}`,
  };
  const { app, page, dataFolder } = await launch({ env });
  await createFirst(page, 'Sample');
  const id = await train(page);

  // At once, before the app has looked again by itself.
  await closeWindow(app);
  const small = await waitForPage(app, '/_shell/jobs.html');
  await expect(small.getByRole('link', { name: /^Train Claims: Sample Tiny/ })).toHaveCount(3);
  await expect(small.getByText(/\d+%/).first()).toBeVisible({ timeout: 15_000 });
  expect(pageAt(app, '/')).toBeUndefined();

  // The second run works now. The user opens the app again from the menu of the system.
  await expect(small.getByRole('link', { name: /^Train Claims: Sample Tiny/ })).toHaveCount(2, {
    timeout: 25_000,
  });
  spawn(electron as unknown as string, launchArguments(dataFolder), { env: launchEnvironment() });
  const again = await waitForPage(app, '/');
  const away = again.getByRole('dialog', { name: 'While the window was closed' });
  await expect(away.getByRole('link', { name: /^Train Claims: Sample Tiny/ })).toHaveCount(1);
  await away.getByRole('button', { name: 'Continue' }).click();
  await again.evaluate((address) => {
    location.hash = address;
  }, `#/training/launches/${id}`);
  await expect(again.getByText('Waiting for the GPU, number 1 in the queue.')).toBeVisible();
  expect((await statesOf(again, id)).sort()).toEqual(['queued', 'running', 'succeeded']);

  // Pause and quit: none of the two may work on without the app.
  await answerQuestions(app, 1);
  expect(trainingPrograms(dataFolder)).toHaveLength(1);
  const end = ended(app);
  await app.evaluate((main) => main.app.quit()).catch(() => {});
  expect(await end).toBe(0);
  expect(trainingPrograms(dataFolder)).toEqual([]);

  // Only a run that the app lets go on can get to its end.
  const next = await launch({ env, dataFolder });
  await expect
    .poll(() => statesOf(next.page, id), { timeout: 40_000 })
    .toEqual(['succeeded', 'succeeded', 'succeeded']);
  rmSync(secrets, { recursive: true, force: true });
});
