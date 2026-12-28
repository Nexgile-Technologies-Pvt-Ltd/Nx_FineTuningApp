/// <reference lib="dom" />
/**
 * Updates in the app with its real screens and the real engine of this repository (#40).
 *
 * Only the last step is played: the new version is put into a folder and not started. The
 * packages themselves are tried by `build/check_update.py`.
 */
import { execFileSync } from 'node:child_process';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import https from 'node:https';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { Page } from '@playwright/test';

import { type Made, Publisher, write } from '../updates/publisher';
import {
  answerQuestions,
  appFolder,
  chooseNext,
  createFirst,
  expect,
  python,
  removeAfterwards,
  test,
} from './app';

const NAME = 'app 9.9.9.test-installer';
const PROGRAM = Buffer.alloc(3_000_000, 'the new program. ');
const publisher = new Publisher();

/** A folder of its own for each test. */
let place: string;
let installed: string;

test.beforeEach(() => {
  place = removeAfterwards(mkdtempSync(path.join(tmpdir(), 'nx update ')));
  installed = path.join(place, 'installed');
  mkdirSync(installed);
});

const realApp = () => ({
  env: {
    NX_ENGINE_COMMAND: JSON.stringify([python, '-X', 'utf8', '-m', 'nx_engine']),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
    NX_UPDATE_KEYS: JSON.stringify(publisher.keys),
    NX_UPDATE_INTO: installed,
  },
});

/** A new workspace, and then the settings. */
async function openSettings(page: Page): Promise<void> {
  await createFirst(page, 'Claims');
  await page.evaluate(() => {
    location.hash = '#/settings';
  });
  await expect(card(page)).toBeVisible();
}
const card = (page: Page) => page.getByRole('region', { name: 'Updates' });

const ask = (page: Page, method: 'GET' | 'PATCH', address: string, json?: unknown) =>
  page.evaluate(
    async (request) => {
      const answer = await window.nx.api.request(request);
      return JSON.parse(new TextDecoder().decode(answer.body));
    },
    { method, path: address, json },
  );
/** What the network log of the app says about updates. */
const connections = async (page: Page): Promise<string[]> =>
  (await ask(page, 'GET', '/api/v1/security/connections')).items
    .filter((one: { purpose: string }) => one.purpose === 'app_update')
    .map((one: { host: string; state: string }) => `${one.host} ${one.state}`);

/** Serves a folder over HTTPS with a certificate that the app is told to trust. */
async function serve(folder: string): Promise<{ address: string; asked: string[] }> {
  execFileSync(python, [path.join(appFolder, 'src/main/e2e/certificate.py'), place]);
  const pem = readFileSync(path.join(place, 'server.pem'));
  const asked: string[] = [];
  const server = https.createServer({ key: pem, cert: pem }, (request, response) => {
    asked.push(request.url ?? '');
    const file = path.join(folder, decodeURIComponent(request.url ?? '').replace(/^\/app\//, ''));
    if (!existsSync(file)) return response.writeHead(404).end();
    return response.writeHead(200).end(readFileSync(file));
  });
  await new Promise<void>((resolve) => server.listen(0, 'localhost', resolve));
  servers.push(server);
  return { address: `https://localhost:${(server.address() as AddressInfo).port}/app`, asked };
}
const servers: https.Server[] = [];
test.afterEach(() => {
  for (const server of servers.splice(0)) server.close();
});

const newVersion = (): Made => publisher.make('9.9.9', { [NAME]: PROGRAM });

test('an update comes from an address that the user allowed, is checked, and is installed', async ({
  launch,
}) => {
  const release = path.join(place, 'release');
  write(release, newVersion());
  const { address, asked } = await serve(release);
  const { app, page } = await launch(realApp());
  await openSettings(page);
  await ask(page, 'PATCH', '/api/v1/security/network-settings', {
    certificate_file: path.join(place, 'authority.pem'),
  });

  // The address is on this computer, so it needs the permission for the own network.
  await card(page).getByLabel('Update address').fill(address);
  await card(page).getByRole('button', { name: 'Save the update settings' }).click();
  await expect(card(page).getByText('localhost is a computer inside your network')).toBeVisible();
  expect(asked).toEqual([]);
  await card(page).getByRole('button', { name: 'Allow this computer inside your network' }).click();

  await expect(card(page).getByRole('status')).toContainText('Version 9.9.9 of');
  await expect(page.getByRole('link', { name: 'Version 9.9.9 is available' })).toBeVisible();
  expect(asked).toEqual(['/app/release.json', '/app/release.json.sig']);
  await card(page)
    .getByRole('button', { name: /^Load version 9\.9\.9/ })
    .click();
  await expect(card(page).getByRole('status')).toContainText('Version 9.9.9 is ready');
  expect(await connections(page)).toContain('localhost done');

  const closed = app.waitForEvent('close');
  await card(page)
    .getByRole('button', { name: /^Restart and install/ })
    .click();
  await closed;
  expect(readFileSync(path.join(installed, NAME)).equals(PROGRAM)).toBe(true);
});

test('a changed byte is refused, and the app goes on as before', async ({ launch }) => {
  const release = path.join(place, 'release');
  write(release, newVersion());
  const changed = Buffer.from(PROGRAM);
  changed[1_500_000] = 0x21;
  writeFileSync(path.join(release, NAME), changed);
  const { app, page } = await launch(realApp());
  await openSettings(page);

  await chooseNext(app, path.join(release, NAME));
  await card(page).getByRole('button', { name: 'Update from a file' }).click();
  await expect(card(page).getByText('is not the file that the maker signed')).toBeVisible();
  await expect(card(page).getByRole('button', { name: /install/i })).toHaveCount(0);

  // The right file, signed by somebody else.
  write(release, new Publisher().make('9.9.9', { [NAME]: PROGRAM }));
  await card(page).getByRole('button', { name: 'Update from a file' }).click();
  await expect(card(page).getByText('does not carry the signature of the maker')).toBeVisible();

  await page
    .getByRole('list', { name: 'System' })
    .getByRole('link', { name: 'Workspaces' })
    .click();
  await expect(page.getByRole('heading', { name: 'Workspaces', level: 1 })).toBeVisible();
  await app.close();
  expect(existsSync(path.join(installed, NAME))).toBe(false);
});

test('an update waits for a job, until the job has ended or the user agrees', async ({
  launch,
}) => {
  const release = path.join(place, 'release');
  write(release, newVersion());
  const env = {
    NX_UPDATE_KEYS: JSON.stringify(publisher.keys),
    NX_UPDATE_INTO: installed,
  };
  for (const agrees of [false, true]) {
    const { app, page, dataFolder } = await launch({ env });
    const job = (state: string) =>
      page.evaluate(
        (json) => window.nx.api.request({ method: 'POST', path: '/api/v1/fake/job', json }),
        { id: 'one', title: 'Sample: Train Claims', state },
      );
    await job('running');
    await chooseNext(app, path.join(release, NAME));
    await page.evaluate(async () => {
      const [file] = await window.nx.files.choose({ kind: 'file' });
      if (file) await window.nx.updates.fromFile(file.id);
    });
    const said = await answerQuestions(app, agrees ? 1 : 0);
    const closed = app.waitForEvent('close');
    const install = () => page.evaluate(() => void window.nx.updates.install());
    await install();
    if (!agrees) {
      await expect.poll(said).toEqual(['asked: “Sample: Train Claims” is still working.']);
      expect(await page.evaluate(async () => (await window.nx.updates.state()).step)).toBe('ready');
      expect(existsSync(path.join(installed, NAME))).toBe(false);
      await job('succeeded');
      await app.evaluate(({ app: electronApp }) => electronApp.quit());
    }
    await closed;
    const calls = path.join(dataFolder, 'job-calls.txt');
    expect(existsSync(calls) ? readFileSync(calls, 'utf8') : '').toBe(agrees ? 'pause one\n' : '');
    expect(readFileSync(path.join(installed, NAME)).equals(PROGRAM)).toBe(true);
    rmSync(path.join(installed, NAME));
  }
});

test('with updates off nobody is asked, and a file works without a network', async ({ launch }) => {
  const release = path.join(place, 'USB stick');
  write(release, newVersion());
  const { app, page } = await launch(realApp());
  await openSettings(page);
  await card(page)
    .getByRole('radio', { name: /Do not ask/ })
    .click();
  await card(page).getByRole('button', { name: 'Save the update settings' }).click();
  await expect(card(page).getByRole('button', { name: /Look for/ })).toHaveCount(0);
  await ask(page, 'PATCH', '/api/v1/security/network-settings', { offline: true });
  // Also when a screen asks for it by mistake.
  await page.evaluate(async () => {
    await window.nx.updates.look();
    await window.nx.updates.load();
  });

  await chooseNext(app, path.join(release, NAME));
  await card(page).getByRole('button', { name: 'Update from a file' }).click();
  await expect(card(page).getByRole('status')).toContainText('installs it when you quit');
  expect(await connections(page)).toEqual([]);
  const all = await ask(page, 'GET', '/api/v1/security/connections');
  expect(all.items).toEqual([]);

  await app.close();
  expect(readFileSync(path.join(installed, NAME)).equals(PROGRAM)).toBe(true);
});

test('closing the app while it checks the workspaces does not bring the old version back', async ({
  launch,
}) => {
  test.slow(); // It starts the app three times.
  const { env } = realApp();
  const first = await launch({ env });
  await createFirst(first.page, 'Claims');
  // The app asks for the second one after the engine has begun to stop.
  await first.page.evaluate(() =>
    window.nx.api.request({
      method: 'POST',
      path: '/api/v1/core/workspaces',
      json: { name: 'Invoices' },
    }),
  );
  await first.app.close();

  // As if an update had just put this version in the place of 0.0.1.
  const { dataFolder } = first;
  const updates = path.join(dataFolder, 'updates');
  const memory = () => JSON.parse(readFileSync(path.join(updates, 'updates.json'), 'utf8'));
  writeFileSync(
    path.join(updates, 'updates.json'),
    JSON.stringify({ ...memory(), version: '0.0.1' }),
  );
  mkdirSync(path.join(updates, '0.0.1'));
  writeFileSync(path.join(updates, '0.0.1', '0.0.1.test-installer'), 'the old program');

  const opening = path.join(place, 'opening');
  const slow = [python, '-X', 'utf8', path.join(appFolder, 'src/main/e2e/slow_to_open.py')];
  const second = await launch({
    env: { ...env, NX_ENGINE_COMMAND: JSON.stringify(slow), NX_TEST_OPENING: opening },
    dataFolder,
    waitForScreen: false,
  });
  await expect.poll(() => existsSync(opening), { timeout: 60_000 }).toBe(true);
  await second.app.close();
  expect(readdirSync(installed)).toEqual([]);
  expect(memory()).toMatchObject({ toCheck: true, wentBack: null });

  const third = await launch({ env, dataFolder });
  await expect.poll(() => memory().toCheck, { timeout: 60_000 }).toBe(false);
  await third.app.close();
  expect(readdirSync(installed)).toEqual([]);
  expect(memory()).toMatchObject({ wentBack: null, news: { kind: 'updated', from: '0.0.1' } });
});
