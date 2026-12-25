/**
 * The screens for documents that a person has to check, with an engine of their own. Everything in
 * it is real, but a small stand-in reads the PDF files, so that some come out with low confidence.
 * engine/nx_engine/modules/sources/tests/review_server.py starts it. All documents are made up.
 */
import { type ChildProcess, spawn } from 'node:child_process';
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { type APIRequestContext, expect, type Page, test } from '@playwright/test';
import { createServer as createWebServer, type ViteDevServer } from 'vite';

const ENGINE = resolve(import.meta.dirname, '../../../engine');

let engine: ChildProcess;
let web: ViteDevServer;
let folder: string;
let address: string;

async function freePort(): Promise<number> {
  const probe = createServer();
  await new Promise<void>((ready) => probe.listen(0, '127.0.0.1', ready));
  const found = probe.address();
  await new Promise((closed) => probe.close(closed));
  if (found === null || typeof found === 'string') throw new Error('no port');
  return found.port;
}

test.beforeAll(async () => {
  folder = mkdtempSync(join(tmpdir(), 'nx sources é '));
  // `uv run nx e2e` puts the Python of the engine first on the path.
  engine = spawn(
    'python',
    ['-m', 'nx_engine.modules.sources.tests.review_server', '--data-dir', join(folder, 'data')],
    {
      cwd: ENGINE,
      stdio: ['pipe', 'pipe', 'inherit'],
      env: {
        ...process.env,
        NX_SAMPLE_FILES: join(folder, 'files'),
        NX_TEST_SECRET_STORE: `file:${join(folder, 'test-secrets.json')}`,
      },
    },
  );
  const token = 'only-for-this-test-0123456789abcdef';
  engine.stdin?.write(`${JSON.stringify({ protocol: 1, token })}\n`);
  if (!engine.stdout) throw new Error('the engine has no output');
  let port = 0;
  for await (const line of createInterface({ input: engine.stdout })) {
    const message = JSON.parse(line) as { event: string; port?: number; detail?: string };
    if (message.event !== 'ready') throw new Error(message.detail ?? line);
    port = message.port ?? 0;
    break;
  }
  const webPort = await freePort();
  web = await createWebServer({
    configFile: resolve(import.meta.dirname, '../vite.web.config.ts'),
    cacheDir: join(folder, 'vite'),
    logLevel: 'error',
    server: {
      port: webPort,
      proxy: {
        '/api': {
          target: `http://127.0.0.1:${port}`,
          headers: { Authorization: `Bearer ${token}` },
        },
      },
    },
  });
  await web.listen();
  address = `http://127.0.0.1:${webPort}`;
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

async function post<T>(request: APIRequestContext, path: string, data = {}): Promise<T> {
  const answer = await request.post(`${address}/api/v1${path}`, {
    data,
    headers: { Origin: address },
  });
  expect(answer.ok(), await answer.text()).toBe(true);
  return (await answer.json()) as T;
}

/** Each test has a project of its own, with the files that it needs. */
async function openQueue(page: Page, title: string, names: readonly string[]): Promise<string> {
  const { request } = page;
  const project = await post<{ id: string }>(request, '/projects', {
    name: title,
    business_unit: 'Claims',
    owner_name: 'Sample Person',
  });
  const batch = await post<{ source_id: string; batch_id: string }>(request, '/sources/uploads', {
    project_id: project.id,
  });
  const uploads = `/sources/uploads/${batch.source_id}/${batch.batch_id}`;
  for (const name of names) {
    const sent = await request.put(`${address}/api/v1${uploads}/file?path=${name}`, {
      data: readFileSync(join(folder, 'files', name)),
      headers: { Origin: address, 'Content-Type': 'application/octet-stream' },
    });
    expect(sent.ok()).toBe(true);
  }
  await post(request, `${uploads}/finish`);
  await page.goto(`${address}/#/sources/review?project=${project.id}`);
  return project.id;
}

const waiting = (page: Page, words: string) => page.getByRole('heading', { name: words });
const rowOf = (page: Page, name: string) =>
  page.getByRole('grid', { name: 'Documents that wait' }).getByRole('row', { name });
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true });

/** What a model line gets: only documents that are ready. */
async function readyNames(page: Page, projectId: string): Promise<string[]> {
  const answer = await page.request.get(
    `${address}/api/v1/sources/documents?project_id=${projectId}&state=ready`,
  );
  const { items } = (await answer.json()) as { items: { name: string }[] };
  return items.map(({ name }) => name).sort();
}

/** Starts the first sync of a source, with the decision of a person that it asks for. */
async function approve(request: APIRequestContext, sync: string, projectId: string) {
  await request.post(`${address}/api/v1${sync}`, { data: {}, headers: { Origin: address } });
  const gates = `/registry/gates?project_id=${projectId}`;
  const { items } = (await (await request.get(`${address}/api/v1${gates}`)).json()) as {
    items: { id: string }[];
  };
  const gate = `/registry/gates/${items[0]?.id}`;
  const { seen } = (await (await request.get(`${address}/api/v1${gate}`)).json()) as {
    seen: string;
  };
  await post(request, `${gate}/decision`, { seen, approve: true, reason: 'A sample' });
  await post(request, sync, {});
}

test('accept: the text is used as it is, and the next document comes', async ({ page }) => {
  const project = await openQueue(page, 'Accept', ['travel.pdf', 'fax.pdf', 'opening-hours.txt']);
  await expect(waiting(page, '2 documents wait for you')).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['opening-hours.txt']);

  await rowOf(page, 'travel.pdf').click();
  await expect(page.getByText('A cancelled trip is paid back once.')).toBeVisible();
  await expect(page.getByText(/read with a confidence of 0\.74/)).toBeVisible();
  await button(page, 'Accept the text').click();

  await expect(page.getByRole('heading', { name: 'fax.pdf' })).toBeVisible();
  await expect(page.getByText(/did not say how sure/)).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['opening-hours.txt', 'travel.pdf']);
  await button(page, 'Accept the text').click();
  await expect(page.getByText('No document waits for you')).toBeVisible();
});

test('correct: words, a cell, a passage that goes and one that is added', async ({ page }) => {
  const project = await openQueue(page, 'Correct', ['claims.pdf']);
  await rowOf(page, 'claims.pdf').click();
  await button(page, 'Correct the text').click();
  await expect(button(page, 'Save')).toHaveAttribute('aria-disabled', 'true');
  await page.getByLabel('Passage 2, Paragraph').fill('Send the claim within 14 days.');
  await page.getByLabel('Row 2, column 2').fill('5000 EUR');
  await button(page, 'Add text below passage 2').click();
  await page.getByLabel('Added text').fill('Weekends count.');

  // The corrections stay while the person looks at another page.
  await button(page, 'Next page').click();
  await button(page, 'Take passage 4 out').click();
  await expect(page.getByText('This passage is taken out:')).toBeVisible();
  await button(page, 'Previous page').click();
  await expect(page.getByLabel('Row 2, column 2')).toHaveValue('5000 EUR');

  // Leaving asks first.
  await page.getByRole('link', { name: 'Sources', exact: true }).click();
  const ask = page.getByRole('alertdialog').or(page.getByRole('dialog'));
  await expect(ask).toContainText('Discard your changes?');
  await page.keyboard.press('Escape');
  await button(page, 'Save 4 corrections').click();
  await expect(page.getByText('No document waits for you')).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['claims.pdf']);

  // The history has the old and the new words.
  await page.goBack();
  await expect(page.getByText('A person corrected this text.')).toBeVisible();
  await expect(page.getByText('Weekends count.')).toBeVisible();
  await button(page, 'Show the old and new words').click();
  await expect(page.getByText('Send the claim within l4 days.')).toBeVisible();
  await expect(page.getByText('(taken out)')).toBeVisible();
});

test('read again: with every page as a picture, and an earlier correction', async ({ page }) => {
  const project = await openQueue(page, 'Read again', ['fax.pdf', 'claims.pdf']);
  await rowOf(page, 'fax.pdf').click();
  await expect(page.getByText('C1ose tne ma1n va1ve first.')).toBeVisible();
  await button(page, 'Read again').click();
  const form = page.getByRole('dialog', { name: 'Read “fax.pdf” again' });
  await form.getByLabel('Read every page as a picture').check();
  await form.getByLabel('Longest time for one document').selectOption('30 minutes');
  await form.getByRole('button', { name: 'Read again' }).click();
  await expect(page.getByRole('heading', { name: 'claims.pdf' })).toBeVisible();
  await expect.poll(() => readyNames(page, project)).toEqual(['fax.pdf']);

  // A correction whose words are not in the new text is not lost. The person decides about it.
  await button(page, 'Correct the text').click();
  await page.getByLabel('Passage 2, Paragraph').fill('Send the claim within two weeks.');
  await button(page, 'Save 1 correction').click();
  await expect(page.getByText('No document waits for you')).toBeVisible();
  await page.goBack();
  await button(page, 'Read again').click();
  await page.getByRole('dialog').getByLabel('Read every page as a picture').check();
  await page.getByRole('dialog').getByRole('button', { name: 'Read again' }).click();
  await expect(waiting(page, '1 document waits for you')).toBeVisible();
  await rowOf(page, 'claims.pdf').click();
  await expect(page.getByText('Corrections of the text before this one')).toBeVisible();
  await expect(page.getByText('Send the claim within two weeks.')).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['fax.pdf']);
});

test('leave out with a reason, and take back', async ({ page }) => {
  const project = await openQueue(page, 'Leave out', ['tariff-2009.pdf', 'opening-hours.txt']);
  await rowOf(page, 'tariff-2009.pdf').click();
  await button(page, 'Leave out').click();
  const form = page.getByRole('dialog', { name: 'Leave “tariff-2009.pdf” out' });
  await form.getByRole('button', { name: 'Leave out' }).click();
  await expect(form.getByText('Write in a few words why it is left out.')).toBeVisible();
  await form.getByLabel('Reason').fill('This tariff is not sold any more.');
  await form.getByRole('button', { name: 'Leave out' }).click();
  await expect(page.getByText('No document waits for you')).toBeVisible();

  await page.goBack();
  await expect(page.getByText('Left out', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('Reason: This tariff is not sold any more.')).toBeVisible();
  await button(page, 'Take it back').click();
  // The doubt about its text is the same as before.
  await expect(page).toHaveURL(/sources\/review/);
  await expect(waiting(page, '1 document waits for you')).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['opening-hours.txt']);
});

test('several documents at once, and the limit', async ({ page }) => {
  const letters = readdirSync(join(folder, 'files')).filter((name) => name.startsWith('letter-'));
  const project = await openQueue(page, 'Groups', [...letters, 'letter.pdf', 'travel.pdf']);
  await expect(waiting(page, '8 documents wait for you')).toBeVisible();

  // Two that were chosen.
  await rowOf(page, 'letter-1.pdf').getByRole('checkbox').check();
  await rowOf(page, 'letter-2.pdf').getByRole('checkbox').check();
  await button(page, 'Leave out: 2 documents that you chose').click();
  await page.getByRole('textbox', { name: 'Reason' }).fill('Only thanks.');
  await page.getByRole('button', { name: 'Leave 2 documents out' }).click();
  await expect(page.getByText('2 documents left out.', { exact: true })).toBeVisible();
  await expect(waiting(page, '6 documents wait for you')).toBeVisible();

  // A lower limit lets one document through.
  await button(page, 'Change the limit').click();
  await page.getByLabel(/when its confidence is below/).fill('70');
  await button(page, 'Save the limit').click();
  await expect(waiting(page, '5 documents wait for you')).toBeVisible();
  expect(await readyNames(page, project)).toEqual(['travel.pdf']);

  // A whole group. The damaged file is another one.
  await button(page, 'Accept: 4 documents in “Read with low confidence”').click();
  await page.getByRole('button', { name: 'Accept 4 documents' }).click();
  await expect(waiting(page, '1 document waits for you')).toBeVisible();
  await expect(rowOf(page, 'letter.pdf')).toBeVisible();
  expect((await readyNames(page, project)).length).toBe(5);

  // A file without text shows its first page, and can only be read again or left out.
  await rowOf(page, 'letter.pdf').click();
  await expect(page.getByAltText('Page 1 of letter.pdf')).toBeVisible();
  await expect(button(page, 'Accept the text')).toHaveCount(0);
  await expect(button(page, 'Correct the text')).toHaveCount(0);
});

test('many changes at once wait, and are released as one batch', async ({ page }) => {
  const { request } = page;
  const place = join(folder, 'shared');
  const write = (from: number, to: number) => {
    mkdirSync(place, { recursive: true });
    for (let at = from; at < to; at++) {
      writeFileSync(join(place, `note-${at}.txt`), `Made-up note ${at}.`);
    }
  };
  write(0, 3);
  const project = await post<{ id: string }>(request, '/projects', {
    name: 'Held back',
    business_unit: 'Claims',
    owner_name: 'Sample Person',
  });
  const source = await post<{ id: string }>(request, '/sources/connections', {
    project_id: project.id,
    name: 'Shared notes',
    kind: 'local_folder',
    settings: { folder: place },
  });
  const sync = `/sources/connections/${source.id}/syncs`;
  await approve(request, sync, project.id);
  const ready = async () => (await readyNames(page, project.id)).length;
  await expect.poll(ready).toBe(3);

  write(3, 28);
  await post(request, sync, {});
  await page.goto(`${address}/#/sources/connections/${source.id}?project=${project.id}`);
  await expect(page.getByText(/^25 documents of this source are held back/)).toBeVisible();
  expect(await ready()).toBe(3);
  await page.getByRole('link', { name: 'Look and decide' }).click();
  await expect(waiting(page, '25 documents of “Shared notes”')).toBeVisible();
  await expect(page.getByText('Many changes at once: 25 documents')).toBeVisible();

  await page.getByRole('gridcell', { name: 'note-10.txt' }).click();
  await expect(page.getByText(/More than 20 documents were new or changed/)).toBeVisible();
  await page.keyboard.press('Escape');
  await button(page, 'Release all 25 documents of “Shared notes”').click();
  await page.getByRole('textbox', { name: 'Reason' }).fill('The notes of this year.');
  await button(page, 'Release all 25 documents').click();
  await expect(page.getByText('Nothing is held back')).toBeVisible();
  await expect.poll(ready).toBe(28);
  await page.getByRole('tab', { name: 'Decided' }).click();
  await expect(page.getByText('The notes of this year.').first()).toBeVisible();
});

test('say who may see the documents, and deal with what fewer people may see', async ({ page }) => {
  const { request } = page;
  const place = join(folder, 'handbook');
  mkdirSync(place, { recursive: true });
  for (const name of ['holidays.txt', 'salaries.txt']) {
    writeFileSync(join(place, name), `Made-up rules in ${name}.`);
  }
  const project = await post<{ id: string }>(request, '/projects', {
    name: 'Handbook',
    business_unit: 'HR',
    owner_name: 'Sample Person',
  });
  await page.goto(`${address}/#/sources?project=${project.id}`);
  await button(page, 'Connect a source').first().click();
  await page.getByLabel('Folder', { exact: true }).fill(place);
  await page.getByLabel('Name', { exact: true }).fill('Handbook');
  await button(page, 'Connect and look').click();
  await expect(
    page.getByText('Choose one. The app keeps it for every document here.'),
  ).toBeVisible();
  await page.getByRole('radio', { name: 'Everybody in the company' }).check();
  await button(page, 'Connect and look').click();
  await expect(page.getByRole('heading', { name: 'Files of “Handbook”' })).toBeVisible();

  const { items } = (await (
    await request.get(`${address}/api/v1/sources/connections?project_id=${project.id}`)
  ).json()) as { items: { id: string }[] };
  const source = `/sources/connections/${items[0]?.id}`;
  await approve(request, `${source}/syncs`, project.id);
  await expect.poll(async () => (await readyNames(page, project.id)).length).toBe(2);

  await page.goto(`${address}/#${source}?project=${project.id}`);
  await expect(page.getByText('Everybody in the company. It counts for 2 documents')).toBeVisible();
  await button(page, 'Enter by hand').click();
  await page.getByRole('radio', { name: 'Certain people and groups' }).check();
  await page.getByRole('textbox', { name: 'Groups' }).fill('HR team');
  await button(page, 'Save').click();
  await expect(page.getByText('HR team. It counts for 2 documents')).toBeVisible();

  // Nothing goes on by itself: the documents wait on a list until somebody has dealt with them.
  await page.getByRole('link', { name: 'Show them, and what was made from them' }).click();
  const rows = page.getByRole('grid', { name: 'Documents that fewer people may see' });
  await rows.getByText('salaries.txt').click();
  const panel = page.getByRole('dialog', { name: 'salaries.txt' });
  await expect(panel.getByText('No dataset and no model has used this document.')).toBeVisible();
  await expect(panel.getByText('HR team')).toBeVisible();
  await panel.getByRole('button', { name: 'Take it off the list' }).click();
  await page.getByRole('textbox', { name: 'What you did' }).fill('Nothing was made from it.');
  await button(page, 'Take off the list').click();
  await expect(rows.getByText('salaries.txt')).toHaveCount(0);
  await expect(rows.getByText('holidays.txt')).toBeVisible();
});

test('compare two readers, choose one, and read again', async ({ page }) => {
  const { request } = page;
  const place = join(folder, 'rates');
  mkdirSync(place, { recursive: true });
  copyFileSync(join(folder, 'files', 'claims.pdf'), join(place, 'claims.pdf'));
  const project = await post<{ id: string }>(request, '/projects', {
    name: 'Rates',
    business_unit: 'Claims',
    owner_name: 'Sample Person',
  });
  const source = await post<{ id: string }>(request, '/sources/connections', {
    project_id: project.id,
    name: 'Rates',
    kind: 'local_folder',
    settings: { folder: place },
  });
  await approve(request, `/sources/connections/${source.id}/syncs`, project.id);
  const states = async () => {
    const list = await request.get(`${address}/api/v1/sources/documents?project_id=${project.id}`);
    return ((await list.json()) as { items: { state: string }[] }).items.map((item) => item.state);
  };
  await expect.poll(states).toEqual(['needs_review']);

  // The stand-in for the document reader takes a 5 for an S. The built-in reader takes the text
  // that the file has.
  await page.goto(`${address}/#/sources/documents?project=${project.id}`);
  await page
    .getByRole('row', { name: /claims\.pdf/ })
    .getByRole('checkbox')
    .check();
  await button(page, 'Compare readers').click();
  await button(page, 'Compare').click();
  await expect(page.getByRole('heading', { name: 'Two readers compared' })).toBeVisible();
  await page.getByLabel('Show').selectOption('The whole text');
  const side = (name: string) => page.getByRole('region', { name });
  await expect(side('Document reader').getByText('S000 EUR')).toBeVisible();
  await expect(side('Built-in reader').getByText('5000 EUR')).toBeVisible();

  // Neither the comparison nor the choice of a reader touches a document that was read already.
  await page.goto(`${address}/#/sources/connections/${source.id}?project=${project.id}`);
  await button(page, 'Choose the readers').click();
  await page.getByLabel('PDF').selectOption('Built-in reader');
  await button(page, 'Save the readers').click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(await states()).toEqual(['needs_review']);

  await button(page, 'Read again').click();
  await page.getByRole('alertdialog').getByRole('button', { name: 'Read again' }).click();
  await expect.poll(states).toEqual(['ready']);
});
