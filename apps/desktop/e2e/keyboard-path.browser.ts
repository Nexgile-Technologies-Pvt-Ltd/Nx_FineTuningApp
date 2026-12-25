/**
 * The main path with the keyboard alone (NFR-15): from a file with questions and answers to a
 * trained model that was tested. Nothing here is clicked, and nothing gets the focus in another way
 * than with the Tab key, the arrows and Enter.
 *
 * `path_engine.py` starts the engine. It is the real one, with made-up models and a made-up
 * training program. The file dialog belongs to the operating system, so the test answers it.
 */
import { type ChildProcess, spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { expect, type Locator, type Page, test } from '@playwright/test';
import { createServer as createWebServer, type ViteDevServer } from 'vite';
import { checkScreen } from './wcag';

const HERE = import.meta.dirname;
const ROWS = resolve(HERE, '../../../docs/api/examples/sample-claims.jsonl');
/** More stops than this to one button, and the screen is not usable with the keyboard. */
const MOST_STOPS = 150;

interface FilePayload {
  name: string;
  mimeType: string;
  buffer: Buffer;
}

let engine: ChildProcess;
let web: ViteDevServer;
let folder: string;
let url: string;

async function freePort(): Promise<number> {
  const probe = createServer();
  await new Promise<void>((ready) => probe.listen(0, '127.0.0.1', ready));
  const address = probe.address();
  await new Promise((closed) => probe.close(closed));
  if (address === null || typeof address === 'string') throw new Error('no port');
  return address.port;
}

test.beforeAll(async () => {
  folder = mkdtempSync(join(tmpdir(), 'nx keyboard é '));
  // `uv run nx e2e` puts the Python of the engine first on the path.
  engine = spawn('python', [join(HERE, 'path_engine.py')], { stdio: ['pipe', 'pipe', 'inherit'] });
  if (!engine.stdout) throw new Error('the engine has no output');
  let about: { url: string; token: string } | null = null;
  for await (const line of createInterface({ input: engine.stdout })) {
    about = JSON.parse(line);
    break;
  }
  if (!about) throw new Error('The engine did not start. The reason is above.');
  const port = await freePort();
  const headers = { Authorization: `Bearer ${about.token}` };
  web = await createWebServer({
    configFile: resolve(HERE, '../vite.web.config.ts'),
    cacheDir: join(folder, 'vite'),
    logLevel: 'error',
    server: { port, proxy: { '/api': { target: about.url, headers } } },
  });
  await web.listen();
  url = `http://127.0.0.1:${port}/`;
});

test.afterAll(async () => {
  await web?.close();
  if (engine) {
    engine.stdin?.end(); // asks for a clean stop
    await new Promise((ended) =>
      engine.exitCode === null ? engine.once('exit', ended) : ended(0),
    );
  }
  rmSync(folder, { recursive: true, force: true, maxRetries: 5 });
});

/** The few things that a person does with a keyboard. */
function keyboard(page: Page) {
  const at = (target: Locator) => target.evaluate((it) => it.contains(document.activeElement));
  const tabTo = async (target: Locator) => {
    await expect(target).toBeVisible();
    for (let stop = 0; stop < MOST_STOPS; stop += 1) {
      if (await at(target)) return;
      await page.keyboard.press('Tab');
    }
    throw new Error(`The Tab key does not reach ${target}.`);
  };
  return {
    tabTo,
    press: async (target: Locator, key = 'Enter') => {
      await tabTo(target);
      await page.keyboard.press(key);
    },
    type: async (target: Locator, words: string) => {
      await tabTo(target);
      await page.keyboard.press('ControlOrMeta+A');
      await page.keyboard.type(words);
      await expect(target).toHaveValue(words);
    },
    /** Tabs, radio buttons and rows are one stop. The arrows go on from there. */
    arrowTo: async (group: Locator, wanted: Locator, key: 'ArrowRight' | 'ArrowDown') => {
      await tabTo(group);
      for (let step = 0; step < 20; step += 1) {
        if (await at(wanted)) return;
        await page.keyboard.press(key);
      }
      throw new Error(`The arrows do not reach ${wanted}.`);
    },
    choose: async (target: Locator, words: string) => {
      await tabTo(target);
      await page.keyboard.type(words);
      const chosen = target.evaluate((it) => (it as HTMLSelectElement).selectedOptions[0]?.text);
      expect(await chosen).toContain(words);
    },
    chooseFile: async (button: Locator, file: string | FilePayload) => {
      const asked = page.waitForEvent('filechooser');
      await tabTo(button);
      await page.keyboard.press('Enter');
      await (await asked).setFiles(file);
    },
  };
}

// The second test looks at what the first one has made.
test.describe.configure({ mode: 'serial' });

test('from a file to a tested model with the keyboard alone', async ({ page }) => {
  test.setTimeout(180_000);
  const { arrowTo, choose, chooseFile, press, tabTo, type } = keyboard(page);
  const button = (name: string | RegExp) => page.getByRole('button', { name }).first();
  const menu = (name: string) =>
    page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });
  const title = page.locator('main h1');
  const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
  const openLine = async () => {
    await press(menu('Model lines'));
    const grid = page.getByRole('grid', { name: 'Model lines' });
    await press(grid.getByRole('row', { name: /Claims triage/ }));
    await expect(title).toHaveText('Claims triage');
  };
  await page.goto(url);

  await test.step('a project and a model line', async () => {
    await press(menu('Model lines'));
    await press(button('Create your first project'));
    await type(dialog.getByLabel('Name', { exact: true }), 'Sample: Claims');
    await type(dialog.getByLabel(/Business unit/), 'Sample: Insurance');
    await type(dialog.getByLabel(/Owner/), 'Dana (made up)');
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    await press(button('Add a model line'));
    await type(dialog.getByLabel('Name', { exact: true }), 'Claims triage');
    await type(dialog.getByLabel(/task/i), 'Say which kind of cost a claim is.');
    await press(dialog.getByRole('button', { name: /Add|Create/ }));
    await expect(title).toHaveText('Claims triage');
    // The heading of the new screen has the focus, so the next Tab goes on from there.
    await expect(title).toBeFocused();
  });

  await test.step('a dataset from a file', async () => {
    await press(page.getByRole('link', { name: 'Open the datasets' }));
    await press(button('New dataset'));
    await type(dialog.getByLabel('Name', { exact: true }), 'Sample claims');
    await press(dialog.getByRole('button', { name: 'Create dataset' }));
    await expect(title).toHaveText('Sample claims, version 1');
    const parts = page.getByRole('tablist', { name: 'Parts of this version' });
    await arrowTo(parts, page.getByRole('tab', { name: 'Import and export' }), 'ArrowRight');
    await chooseFile(button('Choose files'), ROWS);
    // The button is gone. The focus stays in its part of the screen.
    await expect(page.getByText(/^Of the first 400 records/)).toBeVisible();
    await expect(page.getByRole('region', { name: 'Import a file' })).toBeFocused();
    await press(page.getByRole('radio', { name: 'People' }), 'Space');
    await type(page.getByLabel(/What allows you/), 'Made up for a test');
    await press(button('Import the file'));
    await expect(page.getByRole('list', { name: 'Imported files' })).toContainText('Done');
    await arrowTo(parts, page.getByRole('tab', { name: 'Split and overlap' }), 'ArrowRight');
    await press(button('Split rows'));
    await expect(page.getByText('Rows or a test set changed after this check')).toBeVisible();
    await press(button('Check again'));
    await expect(page.getByText('No open overlap')).toBeVisible({ timeout: 20_000 });
    await press(button('Freeze version'));
    await press(dialog.getByRole('button', { name: 'Freeze version' }));
    await expect(dialog).toHaveCount(0);
  });

  await test.step('the fit check, and the reason to train in spite of it', async () => {
    await press(menu('Fit check'));
    const kinds = page.getByRole('group', { name: /How many kinds of work/ });
    const one = kinds.getByRole('radio', { name: 'One kind of work' });
    await arrowTo(kinds, one, 'ArrowDown');
    await expect(one).toBeChecked();
    await press(button('Decide'));
    await press(button('Overrule this'));
    await type(dialog.getByLabel('Who answers for this'), 'Dana Sample');
    await choose(dialog.getByLabel('Main reason'), 'Another reason');
    await type(dialog.getByLabel('Why it is worth it'), 'Made-up data for a test.');
    await press(dialog.getByRole('button', { name: /^Overrule/ }));
    await expect(dialog).toHaveCount(0);
  });

  await test.step('a decision about the dataset, and the training', async () => {
    await press(menu('Training'));
    await press(button('New training'));
    await expect(page.getByText(/This step needs a decision first/)).toBeVisible();
    await press(menu('Decisions'));
    const decisions = page.getByRole('grid', { name: 'Decisions', exact: true });
    await press(decisions.getByRole('row', { name: /Sample claims/ }));
    await press(page.getByRole('radio', { name: 'Approve' }), 'Space');
    await type(page.getByLabel('Reason'), 'I have read 20 of the made-up rows.');
    await press(button('Save the decision'));
    await expect(page.getByText(/Approved/).first()).toBeVisible();
    await press(menu('Training'));
    await press(button('New training'));
    await press(page.getByRole('checkbox', { name: 'Sample Other Student 3B' }), 'Space');
    await press(button('Show the plan'));
    await press(button('Start 1 run'));
    const candidates = page.getByRole('grid', { name: 'Candidates' });
    await expect(candidates).toContainText('Done', { timeout: 30_000 });
  });

  await test.step('a test set, and the test of the new version', async () => {
    await openLine();
    await press(page.getByRole('link', { name: 'Open the tests' }));
    await press(button('New test set'));
    await type(dialog.getByLabel('Name', { exact: true }), 'Sample test');
    await chooseFile(dialog.getByRole('button', { name: 'Choose files' }), sampleCases());
    await expect(dialog).toContainText('sample-cases.csv');
    await press(dialog.getByRole('button', { name: 'Create test set' }));
    await expect(title).toHaveText('Sample test');
    await press(button('Start a run'));
    await expect(dialog.getByLabel('Version', { exact: true })).toContainText('v1');
    await press(dialog.getByRole('button', { name: 'Start the run' }));
    await expect(page.getByText(/^(\d+) of \1 passed$/)).toBeVisible({ timeout: 30_000 });
    await tabTo(page.getByRole('link', { name: 'See every rule' }));
  });
});

test('the screens of a trained and tested model meet the rules', async ({ page, request }) => {
  test.setTimeout(120_000);
  const get = async (path: string) => (await request.get(`${url}api/v1${path}`)).json();
  const project = (await get('/projects')).items[0].id;
  const line = (await get(`/projects/${project}/lines`)).items[0].id;
  const version = (await get(`/registry/versions?line_id=${line}`)).items[0].id;
  const dataset = (await get(`/datasets/versions?project_id=${project}`)).items[0].id;
  const [launch] = await get(`/training/launches?line_id=${line}`);
  const run = launch.runs[0].id;
  const [set] = (await get(`/evaluation/test-sets?line_id=${line}`)).items;
  const { run: tested } = (await get(`/evaluation/runs?line_id=${line}`)).items[0];
  const [answer] = (await get(`/evaluation/runs/${tested.id}/cases`)).items;
  for (const path of [
    `/training/launches/${launch.id}`,
    `/training/runs/${run}`,
    `/training/runs/${run}/fork`,
    `/registry/versions/${version}`,
    `/registry/versions/${version}/export`,
    `/registry/versions/${version}/card`,
    `/registry/datasets/${dataset}/card`,
    `/evaluation/runs/${tested.id}`,
    `/evaluation/runs/${tested.id}/cases/${answer.case_id}`,
    `/evaluation/versions/${version}`,
    `/evaluation/test-sets/${set.test_set.id}`,
    `/projects/lines/${line}`,
    `/datasets/versions/${dataset}`,
  ]) {
    await test.step(path, async () => {
      const found = await checkScreen(page, `${url}#${path}?project=${project}`);
      await expect(page.locator('main h1')).toBeVisible();
      expect.soft(found, path).toEqual([]);
    });
  }
});

function sampleCases(): FilePayload {
  const things = [
    ['train ride', 'travel'],
    ['lunch with a customer', 'meals'],
    ['laptop bag', 'equipment'],
  ];
  const lines = Array.from({ length: 40 }, (_, at) => {
    const [thing, kind] = things[at % 3] ?? [];
    return `"SAMPLE claim ${1001 + at}: one ${thing} for ${20 + at} euros. Which kind is it?",${kind},${kind}`;
  });
  const buffer = Buffer.from(['question,answer,category', ...lines].join('\n'));
  return { name: 'sample-cases.csv', mimeType: 'text/csv', buffer };
}
