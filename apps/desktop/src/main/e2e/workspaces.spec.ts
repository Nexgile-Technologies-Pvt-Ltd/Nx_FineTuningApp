/// <reference lib="dom" />
/** Workspaces in the app with its real screens and the real engine of this repository (#37). */
import { createHash, randomBytes } from 'node:crypto';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { ElectronApplication, Page } from '@playwright/test';

import { appFolder, createFirst, expect, test } from './app';

/** A folder of its own for each test. */
let place: string;

const windows = process.platform === 'win32';
const python = path.resolve(
  appFolder,
  '../../.venv',
  windows ? 'Scripts/python.exe' : 'bin/python',
);
const realApp = () => ({
  env: {
    NX_ENGINE_COMMAND: JSON.stringify([python, '-X', 'utf8', '-m', 'nx_engine']),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    // The secret store of the system is not touched.
    NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
  },
});

test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx plätze '));
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

/** Stands in for the folder chooser of the system. */
const chooseNext = (app: ElectronApplication, folder: string) =>
  app.evaluate(({ dialog }, chosen) => {
    dialog.showOpenDialog = () => Promise.resolve({ canceled: false, filePaths: [chosen] });
  }, folder);

const openList = async (page: Page) => {
  await page.getByRole('link', { name: 'Workspaces', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Workspaces', level: 1 })).toBeVisible();
};

/** The only workspace in the usual folder. */
function usualFolder(dataFolder: string): string {
  const [name] = readdirSync(path.join(dataFolder, 'workspaces'));
  return path.join(dataFolder, 'workspaces', name!);
}

/** The digest of every file that is not written again each time a workspace opens. */
function digests(folder: string): Record<string, string> {
  const files = readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => path.relative(folder, path.join(entry.parentPath, entry.name)))
    .filter((name) => /^(artifacts|runs)/.test(name))
    .sort();
  return Object.fromEntries(
    files.map((name) => [
      name.replaceAll('\\', '/'),
      createHash('sha256')
        .update(readFileSync(path.join(folder, name)))
        .digest('hex'),
    ]),
  );
}

test('a new user reaches an empty project in under 2 minutes without a network', async ({
  launch,
}) => {
  const start = Date.now();
  const { app, page } = await launch(realApp());
  await app.context().setOffline(true);
  await createFirst(page, 'Claims');
  await expect(page.getByRole('button', { name: 'Offline', exact: true })).toBeVisible();
  await page.goto('nx-app://app/#/projects');
  await page.getByRole('button', { name: 'Create your first project' }).click();
  for (const [label, text] of Object.entries({
    Name: 'Triage',
    'Business unit': 'Claims',
    Owner: 'Ada',
  })) {
    await page.getByRole('dialog').getByLabel(label).fill(text);
  }
  await page.getByRole('dialog').getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('heading', { name: 'Triage', level: 1 })).toBeVisible();
  expect(Date.now() - start).toBeLessThan(120_000);

  await page.getByRole('button', { name: 'Offline', exact: true }).click();
  const steps = page.getByRole('grid', { name: 'Steps that need a connection' });
  await expect(steps).toContainText('Load an open model');
});

test('moving a workspace keeps every file', async ({ launch }) => {
  const { app, page, dataFolder } = await launch(realApp());
  await createFirst(page, 'Claims: 2026');
  const old = usualFolder(dataFolder);
  for (let number = 0; number < 40; number += 1) {
    const file = path.join(
      old,
      number % 2 ? 'artifacts' : 'runs',
      `Ordner ${number}`,
      'größe 契約',
    );
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, randomBytes(number * 1000));
  }
  const before = digests(old);
  expect(Object.keys(before).length).toBeGreaterThanOrEqual(40);

  await openList(page);
  await page
    .getByRole('row', { name: /Claims: 2026/ })
    .getByRole('button', { name: 'More' })
    .click();
  await page.getByRole('menuitem', { name: 'Move to another folder' }).click();
  await chooseNext(app, place);
  await page.getByRole('button', { name: 'Choose a folder' }).click();
  const target = path.join(place, 'Claims 2026');
  await expect(page.getByText(target)).toBeVisible();
  await page.getByRole('button', { name: 'Move the workspace' }).click();

  // The app starts again with the workspace in its new place.
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await openList(page);
  await expect(page.getByRole('row', { name: /Claims: 2026/ })).toContainText(target);
  await expect(page.getByRole('row', { name: /Claims: 2026/ })).toContainText('Open now');
  expect(digests(target)).toEqual(before);
  expect(existsSync(old)).toBe(false);
});

test('asks where a workspace is whose folder was renamed by hand', async ({ launch }) => {
  const first = await launch(realApp());
  await createFirst(first.page, 'Claims');
  await first.app.close();
  const old = usualFolder(first.dataFolder);
  const renamed = path.join(place, 'Schäden');
  renameSync(old, renamed);

  const { app, page } = await launch({ ...realApp(), dataFolder: first.dataFolder });
  await expect(page.getByRole('heading', { name: 'Where is your workspace now?' })).toBeVisible();
  await expect(page.getByText(old)).toBeVisible();
  await chooseNext(app, place);
  await page.getByRole('button', { name: 'Choose the folder' }).click();
  await expect(page.getByRole('heading', { name: /There is no workspace in/ })).toBeVisible();
  await chooseNext(app, renamed);
  await page.getByRole('button', { name: 'Choose the folder' }).click();
  await expect(page.getByRole('link', { name: 'Workspace: Claims' })).toBeVisible();
  await openList(page);
  await expect(page.getByText('Folder is missing')).toHaveCount(0);
});

test('warns about a synced folder before anything is created', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  const synced = path.join(place, 'OneDrive - Contoso');
  mkdirSync(synced);
  await expect(page.getByRole('heading', { name: 'Welcome to Nx FineTuningApp' })).toBeVisible();
  await page.getByLabel('In a folder that you choose').check();
  await chooseNext(app, synced);
  await page.getByRole('button', { name: 'Choose a folder' }).click();
  await expect(page.getByText(/OneDrive - Contoso”, which is kept in sync/).first()).toBeVisible();
  // The button is there, says why it cannot be used, and does nothing.
  await page.getByRole('button', { name: 'Create workspace' }).click({ force: true });
  await expect(page.getByRole('heading', { name: 'Welcome to Nx FineTuningApp' })).toBeVisible();
  expect(readdirSync(synced)).toEqual([]);
});

test('a wrong folder does not close the workspace that is open', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  await createFirst(page, 'Claims');
  await openList(page);
  await chooseNext(app, place);
  await page.getByRole('button', { name: 'Open a folder' }).click();
  await expect(page.getByRole('heading', { name: /There is no workspace in/ })).toBeVisible();
  await page.goto('nx-app://app/#/hello');
  await expect(page.getByText('No greetings yet')).toBeVisible();
});

test('switches between two workspaces, and each keeps its own data', async ({ launch }) => {
  const { page } = await launch(realApp());
  await createFirst(page, 'Claims');
  await page.goto('nx-app://app/#/hello');
  await page.getByLabel('Name', { exact: true }).fill('Ada');
  await page.getByRole('button', { name: 'Greet' }).click();
  await expect(page.getByText('Hello, Ada.')).toBeVisible();

  await openList(page);
  await page.getByRole('button', { name: 'Create workspace' }).click();
  await page.getByRole('dialog').getByLabel('Name', { exact: true }).fill('Legal');
  await page.getByRole('button', { name: 'Create and open' }).click();
  await expect(page.getByRole('link', { name: 'Workspace: Legal' })).toBeVisible();
  await page.goto('nx-app://app/#/hello');
  await expect(page.getByText('No greetings yet')).toBeVisible();

  await openList(page);
  await page
    .getByRole('row', { name: /Claims/ })
    .getByRole('button', { name: 'Open' })
    .click();
  await expect(page.getByRole('link', { name: 'Workspace: Claims' })).toBeVisible();
  await page.goto('nx-app://app/#/hello');
  await expect(page.getByText('Hello, Ada.')).toBeVisible();
});
