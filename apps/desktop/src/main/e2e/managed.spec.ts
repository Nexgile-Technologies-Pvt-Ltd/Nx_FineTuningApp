/// <reference lib="dom" />
/** What an organisation has set for its computers (#43), with the real screens and the real engine. */
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { Page } from '@playwright/test';

import { appFolder, createFirst, expect, python, test } from './app';

// Each of them starts the app with the real engine, some more than once.
test.describe.configure({ timeout: 90_000 });

let place: string;
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx managed '));
});
test.afterEach(() => rmSync(place, { recursive: true, force: true, maxRetries: 10 }));

const policyFile = (): string => path.join(place, 'policy.json');
const organisationSets = (values: object): void =>
  writeFileSync(policyFile(), JSON.stringify(values));

const managedApp = () => ({
  dataFolder: path.join(place, 'data'),
  env: {
    NX_ENGINE_COMMAND: JSON.stringify([python, '-X', 'utf8', '-m', 'nx_engine']),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
    NX_POLICY_FILE: policyFile(),
    NX_POLICY_EVERY: '500',
  },
});
const log = (): string => readFileSync(path.join(place, 'data', 'logs', 'desktop.log'), 'utf8');

const settingsScreen = async (page: Page): Promise<void> => {
  await page.getByRole('link', { name: 'Settings', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Updates' })).toBeVisible();
};
const card = (page: Page) => page.getByRole('region', { name: 'Set by your organisation' });
const updateSettings = (page: Page) =>
  page.evaluate(async () => (await window.nx.updates.state()).settings);

const MINE = {
  mode: 'ask',
  address: 'https://my.example.com/nx',
  delayDays: 5,
  stayOn: '',
} as const;
const OTHER = 'https://other.example.com';

test('what the organisation has set is locked, and the own values come back without it', async ({
  launch,
}) => {
  const first = await launch(managedApp());
  await createFirst(first.page, 'Mine');
  await first.page.evaluate((mine) => window.nx.updates.change(mine), MINE);
  await settingsScreen(first.page);
  await expect(card(first.page)).toHaveCount(0);
  await first.app.close();

  organisationSets({
    UpdateMode: 'automatic',
    UpdateAddress: 'https://it.example.com/nx',
    UpdateDelayDays: 'soon',
    TeamServer: 'https://ai.example.com',
    AllowedHosts: ['*.example.com'],
    BackupFolder: path.join(place, '{user}'),
    Unheard: 1,
  });
  const second = await launch(managedApp());
  const { page } = second;
  await expect(page.getByRole('link', { name: 'This computer: Mine' })).toBeVisible();

  // The screens
  await settingsScreen(page);
  await expect(card(page)).toContainText('The app installs them by itself');
  await expect(card(page)).toContainText('https://it.example.com/nx');
  await expect(card(page)).toContainText('*.example.com');
  await expect(card(page)).toContainText('The app cannot use the value for UpdateDelayDays');
  const updates = page.getByRole('region', { name: 'Updates' });
  await expect(updates.getByText('development build')).toBeVisible();
  await page.getByRole('link', { name: 'Workspaces', exact: true }).click();
  const servers = page.getByRole('region', { name: 'Team servers' });
  await expect(servers.getByText('https://ai.example.com')).toBeVisible();
  await expect(servers.getByText('Set by your organisation')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add a team server' })).toHaveCount(0);

  // The bridge
  const locked = {
    mode: 'automatic',
    address: 'https://it.example.com/nx',
    delayDays: 30,
    stayOn: '9.9.9',
  };
  await page.evaluate(
    (address) => window.nx.updates.change({ mode: 'off', address, delayDays: 0, stayOn: '9.9.9' }),
    OTHER,
  );
  expect(await updateSettings(page)).toEqual(locked);
  const added = await page.evaluate(
    (address) => window.nx.servers.add({ address, name: 'Other', internal: true }),
    OTHER,
  );
  expect(added.problem?.code).toBe('desktop.set_by_organisation');
  const [server] = await page.evaluate(async () => (await window.nx.servers.state()).servers);
  const removed = await page.evaluate((id) => window.nx.servers.remove(id), server!.id);
  expect(removed.problem?.code).toBe('desktop.set_by_organisation');

  // The log says what is wrong.
  expect(log()).toContain('UpdateDelayDays, but it has to be a whole number from 0 to 365');
  expect(log()).toContain('Unheard, which this version does not know');

  // A change while the app is open
  organisationSets({ UpdateMode: 'off' });
  await expect(page.getByText('Your organisation has changed settings of this app')).toBeVisible();
  expect(await updateSettings(page)).toEqual(locked);
  await second.app.close();

  rmSync(policyFile());
  const third = await launch(managedApp());
  await expect(third.page.getByRole('link', { name: 'This computer: Mine' })).toBeVisible();
  expect(await updateSettings(third.page)).toEqual({ ...MINE, stayOn: '9.9.9' });
  await third.page.getByRole('link', { name: 'Workspaces', exact: true }).click();
  await expect(third.page.getByRole('button', { name: 'Add a team server' })).toBeVisible();
});

test('a policy that nobody can read does not keep the app from starting', async ({ launch }) => {
  writeFileSync(policyFile(), '{"UpdateMode": ');
  const { page } = await launch(managedApp());
  await createFirst(page, 'Mine');
  await settingsScreen(page);
  await expect(card(page).getByText('Some of it does not work')).toBeVisible();
  await expect(card(page)).toContainText('No other computer');
  await expect(page.getByText('Your organisation has turned updates off in the app')).toBeVisible();
  expect(log()).toContain('The settings of the organisation cannot be read (SyntaxError)');
});
