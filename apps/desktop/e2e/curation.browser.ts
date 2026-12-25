import AxeBuilder from '@axe-core/playwright';
import { type APIRequestContext, expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * Changing chunks by hand (CUR-8): the text, a split, a join, a drop, taking it back, and what
 * happens when the document changes. And the concept map (CUR-9 to CUR-12): a glossary from a
 * file, the review with its passages, a circle, and the export. Everything is real, from the
 * uploaded file to the chunk. The rule for trips is made up.
 */
const RULE = `Book the train at least seven days before the trip. A seat in the first class needs a yes from the head of the team, given in writing before the ticket is bought. The travel desk keeps this letter for three years.

A hotel may cost up to 100 euros a night. For a higher price, write down why no other hotel was free. Add the offers that you compared, and send all of it to the travel desk before the trip.

Hand in every receipt within 30 days. Later receipts need a reason and the yes of the head of the team. The travel desk pays the money back with the next salary, and tells you when a receipt is not clear.
`;

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const real = (name: string) =>
    status.modules.find((it: { name: string }) => it.name === name)?.source === 'real';
  test.skip(
    !['projects', 'sources', 'curation'].every(real),
    'One of the modules `projects`, `sources` and `curation` is switched off.',
  );
});

async function send(
  request: APIRequestContext,
  method: 'post' | 'put',
  path: string,
  data?: object | string,
) {
  const answer = await request[method](`/api/v1${path}`, data === undefined ? {} : { data });
  if (!answer.ok()) throw new Error(`${path}: ${answer.status()} ${await answer.text()}`);
  const text = await answer.text();
  return text ? JSON.parse(text) : null;
}

/** Waits until no work is left, such as reading a file or cutting it. */
async function untilDone(request: APIRequestContext) {
  await expect
    .poll(
      async () => {
        const jobs = await (await request.get('/api/v1/core/jobs?state=active')).json();
        return jobs.items.length;
      },
      { timeout: 30_000 },
    )
    .toBe(0);
}

async function upload(request: APIRequestContext, projectId: string, text: string) {
  const batch = await send(request, 'post', '/sources/uploads', { project_id: projectId });
  const place = `/sources/uploads/${batch.source_id}/${batch.batch_id}`;
  const file = await request.put(`/api/v1${place}/file?path=Travel/rule.txt`, {
    data: Buffer.from(text),
    headers: { 'Content-Type': 'application/octet-stream' },
  });
  expect(file.status()).toBe(204);
  await send(request, 'post', `${place}/finish`);
  await untilDone(request);
}

/** A project with one document, cut into chunks of about 60 tokens. */
async function openChunks(page: Page): Promise<string> {
  const { request } = page;
  const project = await send(request, 'post', '/projects', {
    name: `Sample: Chunks ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Travel',
    owner_name: 'Dana (made up)',
  });
  const here = { project_id: project.id };
  await upload(request, project.id, RULE);
  const [category] = await send(request, 'post', '/curation/categories', {
    ...here,
    categories: [{ name: 'Travel', description: '' }],
  });
  await send(request, 'put', '/curation/categories/folder-rules', {
    ...here,
    rules: [{ folder: 'Travel', category_id: category.id }],
  });
  await send(request, 'post', '/curation/classification/runs', here);
  await untilDone(request);
  await send(request, 'post', '/curation/chunks/runs', {
    ...here,
    settings: { method: 'window', size: 60, overlap: 0, smallest: 0 },
  });
  await untilDone(request);
  await page.goto(`/#/curation?tab=chunks&project=${project.id}`);
  await expect(page.getByRole('heading', { name: 'Chunks in use' })).toBeVisible();
  return project.id;
}

const chunks = (page: Page) => page.getByRole('grid', { name: 'Chunks', exact: true });

const SHOTS = process.env.NX_SHOTS;
/** A picture for a person, when `NX_SHOTS` names a folder. */
async function picture(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
}

async function openRow(page: Page, number: number) {
  await chunks(page).getByRole('row').nth(number).click();
  const panel = page.getByRole('dialog', { name: /^Chunk \d+ of rule\.txt$/ });
  await expect(panel.getByRole('button', { name: 'Change the text' })).toBeVisible();
  return panel;
}

test('a person changes, splits, joins and drops chunks, and takes it back', async ({ page }) => {
  await openChunks(page);
  // The count does not wait for the list. The first row is the head of the table.
  await expect(chunks(page).getByRole('row').nth(1)).toBeVisible();
  const before = await chunks(page).getByRole('row').count();

  await test.step('change the text: the passage stays, and the difference is shown', async () => {
    const panel = await openRow(page, 1);
    await panel.getByRole('button', { name: 'Change the text' }).click();
    const field = panel.getByLabel('Text of the chunk');
    await field.fill((await field.inputValue()).replace('seven days', 'nine days'));
    await panel.getByRole('button', { name: 'Save the text' }).click();
    await expect(panel.getByText('Some words do not stand in the document.')).toBeVisible();
    await expect(panel.locator('ins', { hasText: 'nine' })).toBeVisible();
    await expect(panel.locator('del', { hasText: 'seven' })).toBeVisible();
    await expect(panel.locator('mark')).toContainText('at least seven days');
    await picture(page, 'changed');
    // The open panel. `checkScreen` below loads the page again, which closes it.
    const { violations } = await new AxeBuilder({ page }).include('dialog[open]').analyze();
    expect(violations.map((it) => `${it.id}: ${it.help}`)).toEqual([]);
  });

  await test.step('split', async () => {
    const panel = page.getByRole('dialog', { name: /^Chunk 1 of rule\.txt$/ });
    await panel.getByRole('button', { name: 'Split' }).click();
    await panel.getByRole('radio').first().check();
    await picture(page, 'split');
    await panel.getByRole('button', { name: 'Split' }).click();
    await expect(panel.getByText(/^Split by /)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(chunks(page).getByRole('row')).toHaveCount(before + 1);
  });

  await test.step('join', async () => {
    const panel = await openRow(page, 2);
    await panel.getByRole('button', { name: 'Join with the next one' }).click();
    await picture(page, 'join');
    await panel.getByRole('button', { name: 'Join', exact: true }).click();
    await expect(panel.getByText(/^Made from 2 chunks/)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(chunks(page).getByRole('row')).toHaveCount(before);
  });

  await test.step('drop', async () => {
    const panel = await openRow(page, 1);
    await panel.getByRole('button', { name: 'Do not use it' }).click();
    await expect(page.getByText('The chunk is not used any more.')).toBeVisible();
    await expect(chunks(page).getByRole('row')).toHaveCount(before - 1);
  });

  await test.step('take back: the newest first, and an older one says why not', async () => {
    const made = page.getByRole('grid', { name: 'Changes in use' });
    await expect(made.getByRole('row')).toHaveCount(5);
    await picture(page, 'list');
    expect(await checkScreen(page, page.url())).toEqual([]);
    await made.getByRole('button', { name: /^Undo: Text changed/ }).click();
    await expect(page.getByText('Somebody changed the result of this change later.')).toBeVisible();
    for (const kind of ['Not used', 'Joined', 'Split', 'Text changed']) {
      await page.getByRole('button', { name: `Undo: ${kind}, rule.txt` }).click();
      await expect(page.getByRole('button', { name: `Undo: ${kind}, rule.txt` })).toHaveCount(0);
    }
    await expect(chunks(page).getByRole('row')).toHaveCount(before);
  });
});

test('a change of a document that is new now is shown against the new text', async ({ page }) => {
  const projectId = await openChunks(page);
  const panel = await openRow(page, 1);
  await panel.getByRole('button', { name: 'Change the text' }).click();
  const field = panel.getByLabel('Text of the chunk');
  await field.fill((await field.inputValue()).replace('in writing', 'by email'));
  await panel.getByRole('button', { name: 'Save the text' }).click();
  await expect(panel.getByText(/^Text changed by /)).toBeVisible();

  await upload(page.request, projectId, RULE.replace('seven days', 'ten days'));
  await page.reload();
  await page.getByRole('button', { name: 'Bring up to date' }).click();
  await expect(page.getByText('1 change by hand does not fit the text of today.')).toBeVisible({
    timeout: 30_000,
  });
  const list = page.getByRole('list', { name: 'Changes to decide' });
  await expect(list.locator('del', { hasText: 'ten' })).toBeVisible();
  await expect(list.locator('ins', { hasText: 'seven' })).toBeVisible();
  expect(await checkScreen(page, page.url())).toEqual([]);
  await list.getByRole('button', { name: 'Use the changed text here' }).click();
  await picture(page, 'conflict');
  const text = list.getByLabel('Text of the chunk');
  await text.fill((await text.inputValue()).replace('seven', 'ten'));
  await list.getByRole('button', { name: 'Use this text' }).click();
  await expect(page.getByRole('list', { name: 'Changes to decide' })).toHaveCount(0);
  const now = await openRow(page, 1);
  await expect(now.locator('mark')).toContainText('ten days');
  await expect(now.locator('ins', { hasText: 'email' })).toBeVisible();
});

const GLOSSARY = `id,term,synonyms,definition,part of
T-1,travel desk,,The people who book and pay trips,
T-2,receipt,proof of payment,A paper that shows what somebody paid,travel desk
T-3,first class,,,
T-4,submarine,,A ship that dives,
`;

test('a glossary is imported, reviewed with its passages, and exported again', async ({ page }) => {
  const projectId = await openChunks(page);
  await page.getByRole('tab', { name: 'Concept map' }).click();
  await expect(page.getByText('There is no map yet')).toBeVisible();
  expect(await checkScreen(page, page.url())).toEqual([]);
  const list = page.getByRole('grid', { name: 'Entries of the map' });

  await test.step('see what is in the file, and import it', async () => {
    await page.locator('input[type="file"]').setInputFiles({
      name: 'sample-glossary.csv',
      mimeType: 'text/csv',
      buffer: Buffer.from(GLOSSARY),
    });
    const file = page.getByRole('region', { name: 'What is in the file' });
    await expect(file.getByText('Already in the map')).toBeVisible();
    await expect(file.getByLabel('Term', { exact: true })).toHaveValue('1');
    await picture(page, 'map-file');
    await file.getByRole('button', { name: 'Import as drafts' }).click();
    await expect(page.getByText('6 new entries, 0 changed, 0 as before.').first()).toBeVisible();
    await expect(page.getByText('1 term is not found in the documents.')).toBeVisible({
      timeout: 30_000,
    });
    await expect(list.getByRole('row')).toHaveCount(7);
  });

  await test.step('open the passage of a term, and its chunk', async () => {
    await list.getByText('receipt', { exact: true }).click();
    const panel = page.getByRole('dialog', { name: 'receipt' });
    await expect(panel.getByText('Identifier: T-2')).toBeVisible();
    await expect(panel.locator('blockquote').first()).toContainText('receipt');
    await picture(page, 'map-entry');
    const { violations } = await new AxeBuilder({ page }).include('dialog[open]').analyze();
    expect(violations.map((it) => `${it.id}: ${it.help}`)).toEqual([]);
    await panel.getByRole('button', { name: 'Open the chunk of rule.txt' }).first().click();
    await expect(panel.locator('mark')).toContainText('receipt');
    await panel.getByRole('button', { name: 'Back to the entry' }).click();
    await panel.getByRole('button', { name: 'Confirm', exact: true }).click();
    await expect(panel.getByText(/^Decided by /)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(list.getByRole('row')).toHaveCount(6);
  });

  await test.step('confirm the rest that is found, and leave out what is not', async () => {
    await page.getByLabel('Show', { exact: true }).selectOption('found');
    await expect(list.getByText('submarine')).toHaveCount(0);
    await page.getByRole('button', { name: 'Confirm all of these' }).click();
    const sure = page.getByRole('alertdialog');
    await sure.getByRole('button', { name: 'Confirm all' }).click();
    await expect(sure).toHaveCount(0);
    await page.getByLabel('Show', { exact: true }).selectOption('all');
    await page.getByLabel('State', { exact: true }).selectOption('confirmed');
    await expect(list.getByText('receipt is a part of travel desk')).toBeVisible();
  });

  await test.step('a link that closes a circle is refused', async () => {
    await list.getByText('travel desk', { exact: true }).click();
    const panel = page.getByRole('dialog', { name: 'travel desk' });
    await panel.getByRole('button', { name: 'Add a link' }).click();
    await panel.getByLabel('“travel desk”').selectOption('part_of');
    await panel.getByLabel('Find the other term').fill('receipt');
    await panel.getByRole('radio', { name: /receipt/ }).check();
    await panel.getByRole('button', { name: 'Add the link' }).click();
    await expect(panel.getByText(/goes round in a circle/)).toBeVisible();
    await picture(page, 'map-circle');
    await page.keyboard.press('Escape');
  });

  await test.step('save the map, with the identifiers of the file', async () => {
    const saving = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Save the map' }).click();
    const download = await saving;
    expect(download.suggestedFilename()).toBe('concept-map.csv');
    const text = await (await download.createReadStream()).toArray();
    const saved = Buffer.concat(text).toString();
    expect(saved).toContain('"T-2","receipt"');
    expect(saved).not.toContain('submarine');
    await picture(page, 'map');
    expect(await checkScreen(page, page.url())).toEqual([]);
  });

  await test.step('the document changes, and the app looks for the terms again', async () => {
    await upload(page.request, projectId, RULE.replace(/receipts?/g, 'bill'));
    await page.getByRole('tab', { name: 'Chunks' }).click();
    await page.getByRole('button', { name: 'Bring up to date' }).click();
    await untilDone(page.request);
    await page.getByRole('tab', { name: 'Concept map' }).click();
    await expect(page.getByText('2 terms are not found in the documents.')).toBeVisible();
  });
});

test('the map for a model line: count, mark a term as not needed, and what a comparison needs', async ({
  page,
}) => {
  const { request } = page;
  // `evaluation` may be switched off. This line has no test set either way.
  await page.route('**/api/v1/evaluation/test-sets?*', (route) =>
    route.fulfill({ json: { items: [] } }),
  );
  const projectId = await openChunks(page);
  await page.getByRole('tab', { name: 'Map for models' }).click();
  await expect(page.getByText('This project has no model line yet')).toBeVisible();

  const line = await send(request, 'post', `/projects/${projectId}/lines`, {
    name: 'Sample: Trips',
    task_description: 'Answers questions about trips',
    owner_name: 'Dana (made up)',
  });
  for (const text of ['receipt', 'travel desk']) {
    await send(request, 'post', '/curation/map/terms', { project_id: projectId, text });
  }
  await page.goto(`/#/curation?tab=coverage&project=${projectId}`);
  await page.reload();
  const terms = page.getByRole('grid', { name: 'Terms with their pairs and test cases' });

  await test.step('count the pairs and test cases of each term', async () => {
    await page.getByRole('button', { name: 'Count', exact: true }).click();
    await expect(terms.getByRole('row')).toHaveCount(3);
    await expect(terms.getByText('Few pairs, Few test cases')).toHaveCount(2);
    await expect(page.getByText('2 of 2')).toBeVisible();
    await picture(page, 'lines');
  });

  await test.step('a term that this line does not need is no gap', async () => {
    await terms.getByText('travel desk').click();
    const panel = page.getByRole('dialog', { name: 'travel desk' });
    await expect(panel.getByText('This model line has no test set yet.')).toBeVisible();
    const { violations } = await new AxeBuilder({ page }).include('dialog[open]').analyze();
    expect(violations.map((it) => `${it.id}: ${it.help}`)).toEqual([]);
    await panel.getByRole('button', { name: 'Not needed for this line' }).click();
    await expect(panel).toHaveCount(0);
    await expect(terms.getByRole('row')).toHaveCount(2);
    await expect(page.getByText('1 of 2')).toBeVisible();
  });

  await test.step('nothing is compared before there is a model, and the map stays off', async () => {
    const help = page.getByRole('region', { name: 'Does the map help?' });
    await expect(help.getByText('The map is off for this line')).toBeVisible();
    await expect(help.getByText(/This model line has no finished training/)).toBeVisible();
    await expect(help.getByRole('button', { name: 'Train and compare both' })).toHaveCount(0);
    const refused = await request.put(`/api/v1/curation/map/lines/${line.id}/switch`, {
      data: { on: true },
    });
    expect(refused.status()).toBe(409);
    expect(await checkScreen(page, page.url())).toEqual([]);
  });
});
