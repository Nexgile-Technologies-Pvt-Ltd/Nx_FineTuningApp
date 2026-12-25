/// <reference lib="dom" />
/**
 * The file for support (#42), with the real screens and the real engine.
 *
 * Marker words stand in for documents, prompts, file names and keys. None of them may be in
 * the file, which is opened here with another program than the one that wrote it.
 */
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, rmSync } from 'node:fs';
import os, { tmpdir } from 'node:os';
import path from 'node:path';

import AxeBuilder from '@axe-core/playwright';
import type { ElectronApplication, Page } from '@playwright/test';

import { appFolder, chooseNext, createFirst, expect, python, test } from './app';
import { ask, fill } from './sample-work';

const MARKER = 'Mueller-gegen-Schmidt';
const KEY = 'sk-ant-marker-0123456789abcdef';
/** From the error of the sample job that fails. */
const FROM_AN_ERROR = 'secret text';

let place: string;
let file: string;
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx support '));
  file = path.join(place, 'facts.zip');
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

/** Opens the archive with Python, which also checks each part of it. */
function unzip(): Record<string, string> {
  const read =
    'import json, sys, zipfile\n' +
    'with zipfile.ZipFile(sys.argv[1]) as file:\n' +
    '    assert file.testzip() is None\n' +
    '    print(json.dumps({n: file.read(n).decode() for n in file.namelist()}))';
  return JSON.parse(execFileSync(python, ['-I', '-c', read, file]).toString());
}

async function openWindow(app: ElectronApplication, open: () => Promise<void>): Promise<Page> {
  const opened = app.waitForEvent('window');
  await open();
  const page = await opened;
  await expect(page.getByRole('heading', { name: 'Diagnostics file', level: 1 })).toBeVisible();
  await expect(page.getByText('This is everything that will be in the file.')).toBeVisible({
    timeout: 20_000,
  });
  return page;
}

const section = (page: Page, name: string) => page.getByRole('region', { name, exact: true });
const linesOf = async (page: Page, name: string): Promise<string> =>
  (await section(page, name).getByRole('group').textContent()) ?? '';

test('it has the facts and no word of the work of the user', async ({ launch }) => {
  test.slow();
  const { app, page, dataFolder } = await launch({
    dataFolder: path.join(place, MARKER, 'data'),
    env: {
      NX_ENGINE_COMMAND: JSON.stringify([
        python,
        path.join(appFolder, 'src', 'main', 'e2e', 'engine_with_jobs.py'),
        '--failing-job',
      ]),
      NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
      NX_ENABLE_MODULES: 'curation,datasets,distill,evaluation,router,serving,training',
      NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
    },
  });
  await createFirst(page, `Kanzlei ${MARKER}`);
  await fill(page, MARKER);
  await ask(page, {
    method: 'POST',
    path: '/api/v1/llm/connections',
    json: { name: MARKER, kind: 'anthropic', key: KEY },
  });
  const failed = { path: '/api/v1/core/jobs', query: { kind: 'test.error' } };
  await expect
    .poll(async () => (await ask(page, failed)).items[0]?.state, { timeout: 30_000 })
    .toBe('failed');
  // A question that the bridge refuses leaves a note in the log.
  await page
    .evaluate(
      (marker) =>
        window.nx.api.request({
          path: '/api/v1/core/status',
          headers: { [marker]: marker.repeat(1000) },
        }),
      MARKER,
    )
    .catch(() => {});

  await page.goto('nx-app://app/#/settings');
  const support = await openWindow(app, () =>
    page
      .getByRole('region', { name: 'Diagnostics file' })
      .getByRole('button', { name: 'Create a diagnostics file' })
      .click(),
  );
  await support.screenshot({ path: test.info().outputPath('preview.png') });
  const axe = await new AxeBuilder({ page: support }).setLegacyMode().analyze();
  expect(axe.violations).toEqual([]);

  // What the user takes out is not in the file, and the rest is what they saw.
  await section(support, 'Computer').getByRole('checkbox', { name: 'In the file' }).uncheck();
  await expect(section(support, 'Computer')).toContainText('Not in the file');
  const jobs = await linesOf(support, 'Jobs');
  await chooseNext(app, file);
  await support.getByRole('button', { name: 'Save the file' }).click();
  await expect(support.getByText('The file is saved.')).toBeVisible();
  await support.screenshot({ path: test.info().outputPath('saved.png') });

  const files = unzip();
  expect(Object.keys(files)).toEqual([
    'app.json',
    'hardware.json',
    'settings.json',
    'engine.json',
    'jobs.json',
    'errors.json',
    'log.txt',
  ]);
  expect(files['jobs.json']).toBe(`${jobs}\n`);
  const all = Object.values(files).join('\n').toLowerCase();
  const words = [MARKER, 'Mueller', KEY, FROM_AN_ERROR, 'Kanzlei', 'letters', 'urgency', 'Ada'];
  words.push(dataFolder, place, os.homedir(), os.hostname(), os.userInfo().username);
  for (const word of words)
    expect(all, `"${word}" is in the file`).not.toMatch(
      new RegExp(`(?<![a-z])${word.toLowerCase().replace(/\W/g, '\\$&')}(?![a-z])`),
    );

  expect(JSON.parse(files['jobs.json']!)).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ kind: 'test.error', state: 'failed' }),
      expect.objectContaining({ kind: 'test.count', state: 'running', total: 600 }),
      expect.objectContaining({ state: 'succeeded' }),
    ]),
  );
  expect(JSON.parse(files['engine.json']!)).toMatchObject({
    about: { modules: { datasets: 'real' } },
    workspaces: 1,
    workspace_open: true,
  });
  expect(JSON.parse(files['hardware.json']!)).toHaveProperty('machine');
  expect(files['log.txt']).toContain('The engine is ready');
  expect(files['log.txt']).toContain('Refused nx:api:request');
  expect(files['log.txt']).toContain('test.error failed with ValueError at ');
  expect(JSON.parse(files['errors.json']!)).toMatchObject({ in_the_log: { ValueError: 1 } });
  if (process.env['NX_KEEP_FACTS']) copyFileSync(file, process.env['NX_KEEP_FACTS']);
});

test('it can be made when the engine does not start', async ({ launch }) => {
  const { app, page } = await launch({ behaviour: 'exits', waitForScreen: false });
  await expect(page.getByRole('heading', { name: 'Something is wrong' })).toBeVisible({
    timeout: 15_000,
  });
  await page.screenshot({ path: test.info().outputPath('wrong.png') });
  const support = await openWindow(app, () =>
    page.getByRole('button', { name: 'Create a diagnostics file' }).click(),
  );
  await expect(section(support, 'Errors')).toContainText('"engine": "engine_stopped"');

  // With the keyboard alone.
  await chooseNext(app, file);
  const save = support.getByRole('button', { name: 'Save the file' });
  await save.focus();
  await support.keyboard.press('Enter');
  await expect(support.getByText('The file is saved.')).toBeVisible();
  await expect(save).toBeFocused();
  const files = unzip();
  expect(JSON.parse(files['hardware.json']!)).toEqual({ not_available: 'engine_not_ready' });
  expect(files['log.txt']).toContain('The engine was not started again: engine_stopped.');

  // A second click brings the same window back.
  await page.getByRole('button', { name: 'Create a diagnostics file' }).click();
  expect(app.windows()).toHaveLength(2);
});

test('nothing is saved when nothing is chosen, or the place is gone', async ({ launch }) => {
  const { app, page } = await launch();
  const support = await openWindow(app, () => page.evaluate(() => window.nx.diagnostics.open()));
  await chooseNext(app, path.join(place, 'gone', 'facts.zip'));
  await support.getByRole('button', { name: 'Save the file' }).click();
  await expect(support.getByRole('alert')).toContainText('no longer there');
  for (const box of await support.getByRole('checkbox').all()) await box.uncheck();
  await expect(support.getByText('Nothing is left to save.')).toBeVisible();
  await expect(support.getByRole('button', { name: 'Save the file' })).toBeDisabled();
  expect(existsSync(file)).toBe(false);
});
