/// <reference lib="dom" />
/** The app on a team server (#44): the real screens, two real engines, and a login service that is played. */
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import type { ElectronApplication, Page } from '@playwright/test';

import { answerQuestions, appFolder, createFirst, expect, python, test } from './app';
import { TeamServer } from './team-server';

// Each of them starts the app with the real engine, and some start a second server.
test.describe.configure({ timeout: 90_000 });

let place: string;
let server: TeamServer;

test.beforeAll(async () => {
  test.setTimeout(120_000);
  server = await TeamServer.start();
});
test.afterAll(() => server?.stop());
test.beforeEach(() => {
  place = mkdtempSync(path.join(tmpdir(), 'nx server '));
});
test.afterEach(async () => {
  await server.order('back');
  await server.order('version');
  rmSync(place, { recursive: true, force: true, maxRetries: 10 });
});

const realApp = () => ({
  env: {
    NX_ENGINE_COMMAND: JSON.stringify([python, '-X', 'utf8', '-m', 'nx_engine']),
    NX_RENDERER_DIR: path.join(appFolder, 'out', 'renderer'),
    NX_TEST_SECRET_STORE: `file:${path.join(place, 'secrets.json')}`,
  },
});

/** Sets the authority of the company in the settings of this computer. */
async function trust(page: Page, file: string): Promise<void> {
  const status = await page.evaluate(
    (certificateFile) =>
      window.nx.api
        .request({
          method: 'PATCH',
          path: '/api/v1/security/network-settings',
          json: { certificate_file: certificateFile },
          headers: { 'x-nx-on-this-computer': '1' },
        })
        .then((answer) => answer.status),
    file,
  );
  expect(status).toBe(200);
}

/** A new workspace that trusts the authority of the made-up company. */
async function begin(page: Page, trusted = server): Promise<void> {
  await createFirst(page, 'Mine');
  await trust(page, trusted.certificateFile);
  await page.getByRole('link', { name: 'This computer: Mine' }).click();
}

/** Plays the browser of this person with the last address that the app has opened. */
async function inBrowser(app: ElectronApplication, person: string, on = server): Promise<string> {
  const opened = (): Promise<string[]> =>
    app.evaluate(() => (globalThis as unknown as { seen: string[] }).seen);
  await expect.poll(async () => (await opened()).length).toBeGreaterThan(0);
  const address = (await opened()).at(-1)!.replace('opened: ', '');
  await app.evaluate(() => {
    (globalThis as unknown as { seen: string[] }).seen.length = 0;
  });
  return on.order(`browser ${person} ${address}`);
}

async function addServer(page: Page, name: string, to = server): Promise<void> {
  await page.getByRole('button', { name: 'Add a team server' }).click();
  await page.getByLabel('Address of the server').fill(to.address);
  await page.getByRole('button', { name: 'Look for the server' }).click();
  await expect(page.getByText('Found a team server')).toBeVisible();
  await page.getByLabel('Name', { exact: true }).fill(name);
  await page.getByRole('button', { name: 'Add and sign in' }).click();
}

const onServer = (page: Page, name: string) =>
  page.getByRole('link', { name: `Team server: ${name}` });
const isHere = (page: Page) => page.getByRole('link', { name: 'This computer: Mine' });
const openPlaces = async (page: Page): Promise<void> => {
  await page.getByRole('link', { name: 'Workspaces', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Team servers' })).toBeVisible();
};

/** Signs in as this person, and opens the page to which the server sends the browser. */
async function comeBack(app: ElectronApplication, person: string, on = server): Promise<string> {
  const answer = await fetch(await inBrowser(app, person, on));
  return answer.text();
}

const projectNames = (page: Page): Promise<string[]> =>
  page.evaluate(async () => {
    const answer = await window.nx.api.request({ path: '/api/v1/projects' });
    const { items = [] } = JSON.parse(new TextDecoder().decode(answer.body)) as {
      items?: { name: string }[];
    };
    return items.map((one) => one.name).sort();
  });

async function newProject(page: Page, name: string): Promise<void> {
  await page.goto('nx-app://app/#/projects/all');
  await page.getByRole('button', { name: 'Create a project' }).click();
  for (const [label, text] of Object.entries({
    Name: name,
    'Business unit': 'Sample unit',
    Owner: 'Ana',
  })) {
    await page.getByLabel(label, { exact: true }).fill(text);
  }
}

/** Another request can notice the end of the session first. Its message then covers the button already. */
const createIt = (page: Page): Promise<void> =>
  page.getByRole('button', { name: 'Create project' }).dispatchEvent('click');

test('a user signs in, sees only their projects, and signs out again', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  await answerQuestions(app, 1); // the app opens the browser, which the test plays
  await begin(page);
  await addServer(page, 'Sample team');
  await expect(page.getByText('is open in your browser')).toBeVisible();
  expect(await comeBack(app, 'ben')).toContain('You are signed in');
  await expect(onServer(page, 'Sample team')).toBeVisible();
  const title = () =>
    app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]!.getTitle());
  await expect.poll(title).toContain('Team server Sample team');
  // Only PostgreSQL keeps the projects of different people apart.
  if (process.env['NX_TEST_POSTGRES_URL']) expect(await projectNames(page)).toEqual(['Claims']);

  await openPlaces(page);
  await expect(page.getByText('Ben Osei')).toBeVisible();
  await page
    .getByRole('row', { name: /Sample team/ })
    .getByRole('button', { name: 'More' })
    .click();
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(isHere(page)).toBeVisible();
  await expect.poll(title).not.toContain('Team server');
  expect(await projectNames(page)).toEqual([]);
  await openPlaces(page);
  await expect(page.getByText('Not signed in')).toBeVisible();
  expect(await page.evaluate(() => window.nx.servers.state())).toMatchObject({
    current: null,
    servers: [{ isSignedIn: false, person: null }],
  });
});

test('a session that ends in the middle of a form costs nothing', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  await answerQuestions(app, 1);
  await begin(page);
  await addServer(page, 'Sample team');
  await comeBack(app, 'ana');
  await expect(onServer(page, 'Sample team')).toBeVisible();
  await newProject(page, 'Typed before the end');
  await server.order('end sessions');
  await createIt(page);
  await expect(page.getByText('Your session on this server is over')).toBeVisible();
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await comeBack(app, 'ana');
  await expect(page.getByText('Your session on this server is over')).toBeHidden();
  await expect.poll(() => projectNames(page)).toContain('Typed before the end');
  await expect(page.getByRole('heading', { name: 'Typed before the end' })).toBeVisible();

  // Somebody else signs in: what Ana typed is not sent in their name.
  await newProject(page, 'Typed by Ana');
  await server.order('end sessions');
  await createIt(page);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await comeBack(app, 'ben');
  await expect(page.getByLabel('Owner', { exact: true })).toBeHidden();
  await openPlaces(page);
  await expect(page.getByText('Ben Osei')).toBeVisible();
});

test('without the server, the pages from before can be read', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  await answerQuestions(app, 1);
  await begin(page);
  await addServer(page, 'Sample team');
  await comeBack(app, 'ana');
  await expect(onServer(page, 'Sample team')).toBeVisible();
  await page.goto('nx-app://app/#/projects/all');
  await expect(page.getByRole('main').getByText('Payments').first()).toBeVisible();
  await server.order('away');
  await page.reload();
  await expect(page.getByText('“Sample team” does not answer')).toBeVisible();
  await expect(page.getByRole('main').getByText('Payments').first()).toBeVisible();
  await server.order('back');
  await expect(page.getByText('“Sample team” does not answer')).toBeHidden({ timeout: 20_000 });
});

test('the browser that cannot come back shows a code instead', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  await answerQuestions(app, 1);
  await begin(page);
  await addServer(page, 'Sample team');
  await expect(page.getByText('is open in your browser')).toBeVisible();
  await inBrowser(app, 'eve'); // the first page is left alone
  await page.getByRole('button', { name: 'The browser does not come back' }).click();
  const field = page.getByLabel('Code from the browser');
  await expect(field).toBeVisible();
  const code = await inBrowser(app, 'ben');
  await field.fill('ABCD-EFGH');
  await page.getByRole('dialog').getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('alert').filter({ hasText: /\S/ })).toBeVisible();
  await field.fill(code);
  await page.getByRole('dialog').getByRole('button', { name: 'Sign in' }).click();
  await expect(onServer(page, 'Sample team')).toBeVisible();
});

test('a server that is too new leaves a way out', async ({ launch }) => {
  const dataFolder = path.join(place, 'data');
  const first = await launch({ ...realApp(), dataFolder });
  await answerQuestions(first.app, 1);
  await begin(first.page);
  await addServer(first.page, 'Sample team');
  await comeBack(first.app, 'ana');
  await expect(onServer(first.page, 'Sample team')).toBeVisible();
  await first.app.close();

  await server.order('version 99.0.0');
  const { page } = await launch({ ...realApp(), dataFolder });
  await expect(page.getByText('“Sample team” needs a newer version of this app')).toBeVisible();
  await expect(page.getByText(/99\.0\.0/).first()).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Updates' })).toBeVisible();
  await page.getByRole('button', { name: 'Work on this computer' }).click();
  await expect(isHere(page)).toBeVisible();
});

test('two servers never mix, and a project that was taken away is gone', async ({ launch }) => {
  const other = await TeamServer.start('--key', 'made-up-key-of-the-other-server');
  try {
    const { app, page } = await launch(realApp());
    await answerQuestions(app, 1);
    await begin(page, other);
    await addServer(page, 'Other team', other);
    await page.getByLabel('Key of the server').fill('wrong');
    await page.getByRole('dialog').getByRole('button', { name: 'Sign in' }).click();
    await expect(page.getByRole('alert').filter({ hasText: /\S/ })).toBeVisible();
    await page.getByLabel('Key of the server').fill('made-up-key-of-the-other-server');
    await page.getByRole('dialog').getByRole('button', { name: 'Sign in' }).click();
    await expect(onServer(page, 'Other team')).toBeVisible();
    await newProject(page, 'Only on the other');
    await page.getByRole('button', { name: 'Create project' }).click();
    await expect.poll(() => projectNames(page)).toEqual(['Only on the other']);

    await openPlaces(page);
    await trust(page, server.certificateFile);
    await addServer(page, 'Sample team');
    await comeBack(app, 'ben');
    await expect(onServer(page, 'Sample team')).toBeVisible();
    expect(await projectNames(page)).not.toContain('Only on the other');
    if (process.env['NX_TEST_POSTGRES_URL']) {
      expect(await projectNames(page)).toEqual(['Claims']);
      await server.order('take access');
      const names = projectNames(page); // waits for the next sign-in
      await expect(page.getByText('You have no role on this server any more')).toBeVisible();
      await server.order('give access');
      await page.getByRole('button', { name: 'Not now' }).click();
      expect(await names).toEqual([]);
    }

    // This computer trusts only the authority of the second server by now.
    await openPlaces(page);
    const row = page.getByRole('row', { name: /Other team/ });
    await row.getByRole('button', { name: 'Open' }).click();
    await expect(page.getByText('“Other team” cannot be used now')).toBeVisible();
    await expect(page.getByText('authority that this computer does not know')).toBeVisible();
    await page.getByRole('button', { name: 'Work on this computer' }).click();
    await expect(isHere(page)).toBeVisible();
  } finally {
    await other.stop();
  }
});

test('a link in a message leads to the team server that it names', async ({ launch }) => {
  const { app, page } = await launch(realApp());
  const asked = await answerQuestions(app, 1);
  await begin(page);
  // The system gives the link to a second start of the app, which hands it over.
  const click = (address: string) =>
    app.evaluate(
      ({ app: main }, link) => void main.emit('second-instance', {}, ['app', link]),
      address,
    );
  const link = (to: string): string =>
    `nx-finetuningapp://open?${new URLSearchParams({ path: '/projects/all', server: to })}`;
  await click(link(server.address));
  const { host } = new URL(server.address);
  await expect
    .poll(asked)
    .toContain(`asked: You have not added the team server ${host} to this app.`);
  await expect(isHere(page)).toBeVisible();

  await answerQuestions(app, 1); // forgets the question
  await addServer(page, 'Sample team');
  await comeBack(app, 'ana');
  await expect(onServer(page, 'Sample team')).toBeVisible();
  await page.evaluate(() => window.nx.servers.use(null));
  await expect(isHere(page)).toBeVisible();
  await click(link(server.address));
  await expect(onServer(page, 'Sample team')).toBeVisible();
  await expect(page).toHaveURL('nx-app://app/#/projects/all');
  expect(await asked()).toContain(
    'asked: This belongs to the team server “Sample team”. Go there now?',
  );
});

test('the first admin sets up the login of a new server', async ({ launch }) => {
  const fresh = await TeamServer.start('--new');
  try {
    const { app, page } = await launch(realApp());
    await answerQuestions(app, 1);
    await begin(page, fresh);
    await addServer(page, 'New team', fresh);
    await expect(page.getByText('has no login service yet')).toBeVisible();
    await page.getByRole('button', { name: 'Set up the login of this server' }).click();
    await page.getByLabel('Code for the first setup').fill(await fresh.order('setup code'));
    await page.getByRole('button', { name: 'Continue' }).click();
    await expect(page.getByText('Set up the login of “New team”')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Address of this server' })).toBeVisible();
    await page.getByRole('button', { name: 'Leave the setup' }).click();
    await expect(isHere(page)).toBeVisible();
  } finally {
    await fresh.stop();
  }
});
