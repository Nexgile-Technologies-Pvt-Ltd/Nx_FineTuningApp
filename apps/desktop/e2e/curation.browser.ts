import AxeBuilder from '@axe-core/playwright';
import { type APIRequestContext, expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * Changing chunks by hand (CUR-8): the text, a split, a join, a drop, taking it back, and what
 * happens when the document changes. Everything is real, from the uploaded file to the chunk.
 * The rule for trips is made up.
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
