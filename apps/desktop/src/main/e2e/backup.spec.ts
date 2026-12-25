/// <reference lib="dom" />
/**
 * From one computer to another with one encrypted file (#41): the real screens, and two real engines
 * that share nothing.
 *
 * Between two systems: run this with `NX_BACKUP_OUT=<folder>` on the first one, take the folder to
 * the second one, and run it there with `NX_BACKUP_IN=<folder>`.
 */
import { createHash } from 'node:crypto';
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  truncateSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { ElectronApplication, Page } from '@playwright/test';

import { appFolder, createFirst, expect, test } from './app';

const PASSWORD = 'vier Wörter und ein Punkt.';
const MARKER = 'Mueller-gegen-Schmidt';
const python = path.resolve(
  appFolder,
  '../../.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
);

let place: string;
let backup: string;
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx sicher '));
  mkdirSync(path.join(place, 'usb'));
  backup = path.join(place, 'usb', 'Claims.nxbackup');
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

/** With the sample job of `engine/tests`, which counts to 600 in about a minute. */
const computer = (name: string, withJob: boolean) => ({
  dataFolder: path.join(place, name),
  env: {
    NX_ENGINE_COMMAND: JSON.stringify(
      withJob
        ? [python, path.join(appFolder, 'src', 'main', 'e2e', 'engine_with_jobs.py')]
        : [python, '-X', 'utf8', '-m', 'nx_engine'],
    ),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_ENABLE_MODULES: 'curation,datasets,distill,evaluation,router,serving,training',
    NX_TEST_SECRET_STORE: `file:${path.join(place, `${name}.json`)}`,
  },
});

/** Stands in for the file choosers of the system. */
const chooseNext = (app: ElectronApplication, file: string) =>
  app.evaluate(({ dialog }, chosen) => {
    dialog.showOpenDialog = () => Promise.resolve({ canceled: false, filePaths: [chosen] });
    dialog.showSaveDialog = () => Promise.resolve({ canceled: false, filePath: chosen });
  }, file);

interface Ask {
  method?: 'GET' | 'POST';
  path: string;
  query?: Record<string, string | number>;
  json?: unknown;
  body?: string;
}
async function ask(page: Page, request: Ask) {
  const answer = await page.evaluate(async (value) => {
    const { status, body } = await window.nx.api.request(value);
    return { status, text: new TextDecoder().decode(body) };
  }, request);
  expect(answer.status, `${request.path}: ${answer.text}`).toBeLessThan(300);
  return answer.text === '' ? null : JSON.parse(answer.text);
}

/** A project with a dataset that came from a file, and a job at work. */
async function fill(page: Page): Promise<string> {
  const people = { business_unit: 'Claims', owner_name: 'Ada' };
  const post = (address: string, json: unknown) =>
    ask(page, { method: 'POST', path: `/api/v1${address}`, json });
  const project = await post('/projects', { name: `Triage ${MARKER}`, ...people });
  const line = await post(`/projects/${project.id}/lines`, {
    name: 'Letters',
    task_description: 'Sort letters by urgency.',
    owner_name: 'Ada',
  });
  const version = await post('/datasets/versions', {
    project_id: project.id,
    line_id: line.id,
    name: 'Letters of March',
  });
  const rows = Array.from({ length: 200 }, (_, number) =>
    JSON.stringify({
      messages: [
        { role: 'user', content: `Letter ${number} about ${MARKER}` },
        { role: 'assistant', content: number % 2 ? 'urgent' : 'later' },
      ],
    }),
  );
  const file = await ask(page, {
    method: 'POST',
    path: '/api/v1/datasets/files',
    query: { name: 'letters.jsonl' },
    body: rows.join('\n'),
  });
  await post(`/datasets/versions/${version.id}/imports`, {
    digest: file.digest,
    name: 'letters.jsonl',
    settings: { written_by: 'people', licence: 'Own' },
  });
  const imports = () => ask(page, { path: `/api/v1/datasets/versions/${version.id}/imports` });
  await expect.poll(async () => (await imports())[0].state, { timeout: 30_000 }).toBe('succeeded');
  return version.id;
}

/** Everything that the engine tells about the work of the user. */
async function tell(page: Page, version: string) {
  const { items: projects } = await ask(page, { path: '/api/v1/projects' });
  const about = `/api/v1/datasets/versions/${version}`;
  return {
    projects,
    lines: await ask(page, { path: `/api/v1/projects/${projects[0].id}/lines` }),
    version: await ask(page, { path: about }),
    rows: await ask(page, { path: `${about}/rows`, query: { limit: 200 } }),
    imports: await ask(page, { path: `${about}/imports` }),
  };
}

const log = async (page: Page): Promise<{ id: string; action: string; digest: string }[]> =>
  (await ask(page, { path: '/api/v1/security/activity', query: { limit: 200 } })).items;

/** The digest of every file beside the database. Their names in `artifacts` are digests as well. */
function digests(dataFolder: string, index: number): Record<string, string> {
  const all = path.join(dataFolder, 'workspaces');
  const folder = path.join(all, readdirSync(all).sort()[index] ?? '');
  const files = readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => path.relative(folder, path.join(entry.parentPath, entry.name)))
    .filter((name) => /^(artifacts|runs)/.test(name));
  return Object.fromEntries(
    files.map((name) => [
      name.replaceAll('\\', '/'),
      createHash('sha256')
        .update(readFileSync(path.join(folder, name)))
        .digest('hex'),
    ]),
  );
}

/** Backups need two functions of the engine that other people make (docs/decisions/E03.7.md). */
async function skipWithoutBackups(page: Page): Promise<void> {
  const { available } = await page.evaluate(() => window.nx.backups.state());
  test.skip(!available, 'The engine cannot make a backup yet.');
}

async function makeBackup(app: ElectronApplication, page: Page): Promise<void> {
  await page.goto('nx-app://app/#/settings');
  const card = page.getByRole('region', { name: 'Backup' });
  await expect(card).toContainText('There is no backup of this workspace yet');
  await card.getByRole('button', { name: 'Make a backup now' }).click();
  await page.getByLabel('Password for the backup').fill(PASSWORD);
  await page.getByLabel('The same password again').fill(PASSWORD);
  await page.screenshot({ path: test.info().outputPath('make.png') });
  await chooseNext(app, backup);
  await page.getByRole('button', { name: 'Choose the place and start' }).click();
  await expect(card).toContainText('Last backup:', { timeout: 30_000 });
  await expect(card).toContainText('Claims.nxbackup');
  await page.screenshot({ path: test.info().outputPath('made.png') });
}

async function checkBackup(app: ElectronApplication, page: Page, file: string, password: string) {
  await page.getByRole('button', { name: 'Restore a backup' }).click();
  const dialog = page.getByRole('dialog', { name: 'Restore a backup' });
  await chooseNext(app, file);
  await dialog.getByRole('button', { name: 'Choose the file' }).click();
  await dialog.getByLabel('Password of the backup').fill(password);
  await dialog.getByRole('button', { name: 'Check the backup' }).click();
  return dialog;
}

test('a workspace goes to a new computer while a job works', async ({ launch }) => {
  test.slow();
  const old = await launch(computer('old', true));
  await skipWithoutBackups(old.page);
  await createFirst(old.page, 'Claims');
  const version = await fill(old.page);
  const jobs = await ask(old.page, { path: '/api/v1/core/jobs', query: { kind: 'test.count' } });
  expect(jobs.items[0].state).toBe('running');
  await makeBackup(old.app, old.page);
  // The job went on.
  const later = await ask(old.page, { path: '/api/v1/core/jobs', query: { kind: 'test.count' } });
  expect(later.items[0]).toMatchObject({ state: 'running', id: jobs.items[0].id });
  const before = await tell(old.page, version);
  const logBefore = await log(old.page);
  const filesBefore = digests(old.dataFolder, 0);
  expect(Object.keys(filesBefore).length).toBeGreaterThan(0);

  // Nobody reads anything in the file, and nothing is left beside it.
  const raw = readFileSync(backup).toString('latin1');
  for (const word of [MARKER, 'Letters', 'Claims', 'workspace', 'SQLite', PASSWORD.slice(0, 4)]) {
    expect(raw).not.toContain(word);
  }
  expect(readdirSync(path.dirname(backup))).toEqual(['Claims.nxbackup']);

  const out = process.env['NX_BACKUP_OUT'];
  if (out) {
    mkdirSync(out, { recursive: true });
    copyFileSync(backup, path.join(out, 'Claims.nxbackup'));
    const facts: Facts = { system: process.platform, version, before, filesBefore };
    writeFileSync(path.join(out, 'facts.json'), JSON.stringify(facts));
  }

  const { app, page, dataFolder } = await launch(computer('new', false));
  await expect(page.getByRole('heading', { name: 'Welcome to Nx FineTuningApp' })).toBeVisible();
  const dialog = await checkBackup(app, page, backup, 'not this password');
  await expect(dialog.getByRole('alert').first()).toContainText(
    'This password does not open the backup',
  );
  expect(readdirSync(dataFolder)).not.toContain('workspaces');
  await page.screenshot({ path: test.info().outputPath('wrong.png') });
  await dialog.getByLabel('Password of the backup').fill(PASSWORD);
  await dialog.getByRole('button', { name: 'Check the backup' }).click();
  await expect(dialog).toContainText('It holds the workspace “Claims”');
  await page.screenshot({ path: test.info().outputPath('checked.png') });
  await dialog.getByRole('button', { name: 'Restore as a new workspace' }).click();

  const news = page.getByRole('dialog', { name: 'The backup was restored' });
  await expect(news).toBeVisible({ timeout: 30_000 });
  await page.screenshot({ path: test.info().outputPath('restored.png') });
  await news.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByRole('link', { name: 'Workspace: Claims' })).toBeVisible();

  expect(await tell(page, version)).toEqual(before);
  const files = digests(dataFolder, 0);
  expect(files).toMatchObject(filesBefore);
  // The whole log until the backup is there, and it is unbroken.
  const logNow = await log(page);
  const started = logBefore.findIndex(({ action }) => action === 'desktop.backup_started');
  expect(started).toBeGreaterThanOrEqual(0);
  expect(logNow).toEqual(expect.arrayContaining(logBefore.slice(started)));
  expect(logNow.map(({ action }) => action)).toContain('desktop.backup_restored');
  // A job that was at work is there, and does not start by itself on another computer.
  const here = await ask(page, { path: '/api/v1/core/jobs', query: { kind: 'test.count' } });
  expect(here.items[0]).toMatchObject({ id: jobs.items[0].id });
  expect(here.items[0].state).not.toBe('running');

  // The new computer keeps the key, so the workspace opens there again.
  await app.close();
  const again = await launch(computer('new', false));
  await expect(again.page.getByRole('link', { name: 'Workspace: Claims' })).toBeVisible();
});

interface Facts {
  system: string;
  version: string;
  before: Awaited<ReturnType<typeof tell>>;
  filesBefore: Record<string, string>;
}

test('a backup from another system', async ({ launch }) => {
  const from = process.env['NX_BACKUP_IN'] ?? '';
  test.skip(from === '', 'Needs NX_BACKUP_IN, see the top of this file');
  const facts = JSON.parse(readFileSync(path.join(from, 'facts.json'), 'utf8')) as Facts;
  console.log(`Made on ${facts.system}, restored on ${process.platform}`);
  const { app, page, dataFolder } = await launch(computer('new', false));
  const dialog = await checkBackup(app, page, path.join(from, 'Claims.nxbackup'), PASSWORD);
  await dialog.getByRole('button', { name: 'Restore as a new workspace' }).click();
  const news = page.getByRole('dialog', { name: 'The backup was restored' });
  await news.getByRole('button', { name: 'Continue' }).click({ timeout: 30_000 });
  expect(await tell(page, facts.version)).toEqual(facts.before);
  expect(digests(dataFolder, 0)).toMatchObject(facts.filesBefore);
});

test('a restore beside the workspace that is there, and a damaged file', async ({ launch }) => {
  const { app, page, dataFolder } = await launch(computer('one', false));
  await skipWithoutBackups(page);
  await createFirst(page, 'Claims');
  const version = await fill(page);
  const before = await tell(page, version);
  await makeBackup(app, page);

  const damaged = path.join(place, 'usb', 'damaged.nxbackup');
  copyFileSync(backup, damaged);
  truncateSync(damaged, statSync(damaged).size - 1);
  await page.goto('nx-app://app/#/desktop/workspaces');
  const dialog = await checkBackup(app, page, damaged, PASSWORD);
  await expect(dialog.getByRole('alert').first()).toContainText('is missing or was changed');
  expect(readdirSync(path.join(dataFolder, 'workspaces'))).toHaveLength(1);

  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await checkBackup(app, page, backup, PASSWORD);
  await dialog.getByRole('button', { name: 'Restore as a new workspace' }).click();
  const news = page.getByRole('dialog', { name: 'The backup was restored' });
  await news.getByRole('button', { name: 'Continue' }).click({ timeout: 30_000 });
  await expect(page.getByRole('link', { name: 'Workspace: Claims (restored)' })).toBeVisible();
  expect(await tell(page, version)).toEqual(before);
  expect(digests(dataFolder, 1)).toMatchObject(digests(dataFolder, 0));

  await page.goto('nx-app://app/#/desktop/workspaces');
  await expect(page.getByRole('row', { name: /Claims/ })).toHaveCount(2);
  const stolen = await page.evaluate(() =>
    window.nx.api.request({ method: 'POST', path: '/api/v1/desktop/backup%2Dcopy' }),
  );
  expect(stolen.status).toBe(404);
});
