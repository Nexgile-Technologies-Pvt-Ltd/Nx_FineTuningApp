/**
 * Scenario 1: from a folder to a dataset (#204). The user connects a SharePoint library with 100
 * files. The app reads, sorts and cleans them, cuts them into passages and writes questions with
 * answers, and each of them opens the passage that it came from.
 */

import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { expect, test, unwrap } from '../support/app';
import type { Page } from '../support/playwright.mjs';
import { type Company, type CompanyFile, type Fate, startCompany } from './company';

test.describe.configure({ mode: 'serial' });

const MINUTE = 60_000;
/** Some steps read or ask about all documents. */
const LONG = { timeout: 3 * MINUTE };
const HAS_READER = Boolean(process.env.NX_DOCUMENT_READER);
const NO_READER = 'the document reader is not installed. Name its folder in NX_DOCUMENT_READER.';

/** Its second page is so short that both pages become one passage. */
const OVER_TWO_PAGES = 'Museum approval 61.pdf';

const SOURCE = 'Rules of Sample Mutual';
const DATASET = 'Questions about the rules';
/** The made-up teacher says this in some answers, although no document does. */
const INVENTED = 'is decided anew every year';
const DEPARTMENTS = [
  'Claims handling',
  'Underwriting',
  'Travel expenses',
  'Data protection',
  'Complaints',
];

let company: Company;
let projectId: string;
let lineId: string;
let modelId: string;
/** The paths of the documents that a person removed because they are copies. */
const removed = new Set<string>();

test.beforeAll(async () => {
  company = await startCompany();
});
test.afterAll(() => company?.stop());

test('the user connects a SharePoint library', async ({ screens, goTo, engine, evidence }) => {
  evidence.standIn('SharePoint', 'stand-in only, a made-up library behind a made-up proxy');
  await prepare(engine);
  await goTo(`/sources?project=${projectId}`);
  await screens.getByRole('button', { name: 'Connect a source' }).first().click();
  await screens.getByRole('radio', { name: 'In SharePoint' }).check();
  await screens.getByLabel('Address of the site').fill(company.site);
  await screens.getByLabel('Tenant ID').fill(company.tenant);
  await screens.getByLabel('Client ID').fill(company.client_id);
  await screens.getByLabel('Client secret').fill(company.secret);
  await screens.getByLabel('Name', { exact: true }).fill(SOURCE);
  await screens.getByRole('checkbox', { name: /^Let the app connect to/ }).check();
  await screens.getByRole('button', { name: 'Connect', exact: true }).click();
  await screens.getByRole('button', { name: /^Open “Claims/ }).click();
  await screens.getByRole('button', { name: 'Read “Documents”' }).click();
  await expect(screens.getByRole('heading', { name: `Files of “${SOURCE}”` })).toBeVisible();
  // The user sees what will happen before anything is stored.
  await expect(screens.getByText('PDF: 24 files', { exact: false })).toBeVisible();
  await expect(screens.getByText('The app will skip 2 of these files.')).toBeVisible();
});

test('a person says yes to the new source before anything comes in', async ({
  screens,
  goTo,
  engine,
}) => {
  const source = await theSource(engine);
  await goTo(`/sources/connections/${source.id}/scope?project=${source.project_id}`);
  await screens.getByRole('button', { name: 'Start the first sync' }).click();
  await screens.getByRole('link', { name: 'Open “Decisions”' }).click();
  const question = `Take in the documents of “${SOURCE}”`;
  await screens.getByRole('gridcell', { name: question }).click();
  await expect(screens.getByRole('heading', { name: question })).toBeVisible();
  await expect(screens.getByRole('gridcell', { name: /^100 files, / }).first()).toBeVisible();
  expect((await theSource(engine)).documents_by_state).toEqual({});
  await approve(screens, 'Sample Mutual answers questions from these rules.');
});

test('the connection drops during the sync, and nothing is lost', async ({
  screens,
  goTo,
  engine,
}) => {
  const source = await theSource(engine);
  await company.dropAfter(40);
  await goTo(`/sources/connections/${source.id}/scope?project=${source.project_id}`);
  await screens.getByRole('button', { name: 'Start the first sync' }).click();
  // The app tries again for a while before it gives up.
  await expect(screens.getByText('Microsoft Graph does not answer.').first()).toBeVisible({
    timeout: 3 * MINUTE,
  });
  const states = (await theSource(engine)).documents_by_state;
  const kept = Object.values(states).reduce((sum, count) => sum + count, 0);
  expect(kept).toBeGreaterThanOrEqual(40);
  expect(kept).toBeLessThan(company.files.length);
});

test('the next sync goes on where the last one stopped', async ({ screens, goTo, engine }) => {
  const source = await theSource(engine);
  await company.restore();
  await goTo(`/sources/connections/${source.id}?project=${source.project_id}`);
  await screens.getByRole('button', { name: 'Sync now' }).click();
  await expect
    .poll(async () => (await theSource(engine)).last_sync?.state, { timeout: 3 * MINUTE })
    .toBe('finished');
  const { last_sync } = await theSource(engine);
  expect(last_sync?.counts.found).toBe(company.files.length);
  expect(last_sync?.counts.skipped).toBe(filesWith('damaged').length);
  // Every file is there once, and nothing was read for the second time without a reason.
  const documents = await allDocuments(engine);
  expect(documents.map((it) => it.path).sort()).toEqual(company.files.map((it) => it.path).sort());
  const { methods, downloads } = await company.report();
  expect(Math.max(...Object.values(downloads))).toBeLessThanOrEqual(2);
  // The app may only read at the source (SRC-6). The one POST is the sign-in.
  expect(methods.filter((it) => !it.startsWith('GET '))).toEqual([
    'POST login.microsoftonline.com',
  ]);
});

test('every file is read, or the user sees why not', async ({
  screens,
  goTo,
  engine,
  evidence,
}) => {
  test.setTimeout(40 * MINUTE);
  const unread = readable().length < company.files.length - filesWith('damaged').length;
  if (unread) evidence.note(`Not run: Word files, web pages, PDFs and scans, because ${NO_READER}`);
  await expect
    .poll(async () => (await theSource(engine)).documents_by_state['ready'], {
      timeout: 38 * MINUTE,
      intervals: [2000, 5000],
    })
    .toBe(readable().length);
  const documents = await allDocuments(engine);
  const skipped = documents.filter((it) => it.state === 'skipped');
  expect(skipped.map((it) => it.path).sort()).toEqual(
    filesWith('damaged')
      .map((it) => it.path)
      .sort(),
  );
  await goTo(`/sources/documents?project=${projectId}`);
  await screens.getByLabel('State').selectOption('skipped');
  for (const document of skipped) {
    await screens.getByRole('gridcell', { name: document.name, exact: true }).click();
    await expect(screens.getByRole('dialog').getByText(document.state_reason ?? '')).toBeVisible();
    await screens.keyboard.press('Escape');
  }
});

test('personal data comes out before anything else happens', async ({ screens, goTo }) => {
  await goTo(`/curation?tab=privacy&project=${projectId}`);
  await screens.getByRole('button', { name: /^Check (all|new) documents$/ }).click();
  await expect(fact(screens, 'Documents checked')).toHaveText(String(readable().length), LONG);
  // The planted address is in a few documents and in the copy of one of them.
  const addresses = screens.getByRole('row', { name: /^Email addresses/ });
  await expect(addresses).toContainText(String(readable().filter((it) => it.has_address).length));
});

test('the documents are sorted into the categories of the company', async ({ screens, goTo }) => {
  await goTo(`/curation/categories?project=${projectId}`);
  await screens
    .getByLabel('A whole list, one category in each line')
    .fill(DEPARTMENTS.map((name) => `${name}: rules of this department`).join('\n'));
  await screens.getByRole('button', { name: 'Add the list' }).click();
  await expect(screens.getByRole('gridcell', { name: 'Complaints', exact: true })).toBeVisible();
  await screens.getByLabel('Model', { exact: true }).selectOption({ index: 1 });
  await screens.getByRole('button', { name: 'Save the model and the limit' }).click();
  await expect(screens.getByText('Choose a model below first.')).toBeHidden();

  await goTo(`/curation?tab=categories&project=${projectId}`);
  await screens.getByRole('button', { name: 'Sort all documents' }).click();
  // A document that names two departments waits for a person, who opens it and decides.
  const doubtful = readable().filter((it) => it.guide?.other_department);
  const waiting = screens.getByRole('grid', { name: 'Sorted documents' });
  await expect(waiting.getByText('The app is not sure')).toHaveCount(doubtful.length, LONG);
  for (const { path, guide } of doubtful) {
    await waiting.getByRole('gridcell', { name: nameOf(path), exact: true }).click();
    const panel = screens.getByRole('dialog', { name: nameOf(path) });
    await panel.getByLabel('Category').selectOption(guide?.department ?? '');
    await panel.getByRole('button', { name: 'Put here' }).click();
    await expect(panel).toBeHidden();
  }
  await expect(fact(screens, 'With a category')).toHaveText(String(readable().length));
});

test('the planted copies are found, and a person decides about the unclear ones', async ({
  screens,
  goTo,
  engine,
}) => {
  await goTo(`/curation?tab=duplicates&project=${projectId}`);
  await screens.getByRole('button', { name: /^Look (for duplicates|again)$/ }).click();
  await expect(fact(screens, 'Documents compared')).toHaveText(String(readable().length), LONG);
  const clear = readable().filter((it) =>
    ['same_file', 'same_text', 'near_copy'].includes(it.fate),
  );
  const unclear = readable().filter((it) => ['other_number', 'same_meaning'].includes(it.fate));
  await expect(fact(screens, 'Suggested for removal')).toHaveText(String(clear.length));
  await expect(fact(screens, 'To compare by a person')).toHaveText(String(unclear.length));
  // Each group holds one planted copy and its original, and nothing else.
  const { items: groups } = await unwrap(
    engine.GET('/api/v1/curation/duplicates/groups', {
      params: { query: { project_id: projectId, limit: 100 } },
    }),
  );
  const pair = (paths: string[]) => paths.sort().join(' = ');
  expect(groups.map((it) => pair(it.documents.map((one) => one.path))).sort()).toEqual(
    [...clear, ...unclear].map((it) => pair([it.path, it.original ?? ''])).sort(),
  );

  for (const document of groups.flatMap((it) => it.documents)) {
    if (document.state === 'suggested') removed.add(document.path);
  }
  await screens.getByRole('button', { name: `Remove ${clear.length} copies` }).click();
  await screens
    .getByRole('alertdialog')
    .getByRole('button', { name: 'Remove', exact: true })
    .click();
  await expect(fact(screens, 'Removed')).toHaveText(String(clear.length));

  const open = screens.getByRole('grid', { name: 'Groups of duplicates' }).getByRole('row');
  for (const { documents } of groups.filter((it) => it.look > 0)) {
    const isOtherNumber = documents.some(
      (one) => unclear.find((it) => it.path === one.path)?.fate === 'other_number',
    );
    await open
      .filter({ hasText: documents[0]?.name ?? '' })
      .first()
      .click();
    const panel = screens.getByRole('dialog');
    if (isOtherNumber) {
      // Two amounts: that is another rule, and not a copy.
      await panel.getByRole('button', { name: 'Compare', exact: true }).click();
      await panel.getByRole('button', { name: 'Keep them all' }).click();
      await expect(panel.getByRole('button', { name: 'Keep them all' })).toBeHidden();
    } else {
      await panel.getByRole('checkbox', { name: documents[1]?.name ?? '' }).check();
      await panel.getByRole('button', { name: 'Remove 1 document' }).click();
      await expect(panel.getByRole('button', { name: 'Undo the removal' })).toBeVisible();
      removed.add(documents[1]?.path ?? '');
    }
    await screens.keyboard.press('Escape');
    await expect(open.filter({ hasText: documents[0]?.name ?? '' })).toHaveCount(0);
  }
  const same = unclear.filter((it) => it.fate === 'same_meaning').length;
  await expect(fact(screens, 'Removed')).toHaveText(String(clear.length + same));
  await expect(fact(screens, 'To compare by a person')).toHaveText('0');
});

test('the documents are cut into passages', async ({ screens, goTo }) => {
  await goTo(`/curation?tab=chunks&project=${projectId}`);
  await screens.getByRole('button', { name: 'Show a preview' }).click();
  await expect(screens.getByRole('region', { name: 'Preview' })).toBeVisible(LONG);
  await screens.getByRole('button', { name: 'Cut all documents' }).click();
  await expect(fact(screens, 'Documents')).toHaveText(String(inUse().length), LONG);
  await expect(screens.getByText('Size of the chunks')).toBeVisible();
});

test('a model writes questions and answers for every passage', async ({ screens, goTo }) => {
  await goTo(`/datasets?project=${projectId}&line=${lineId}`);
  await screens.getByRole('button', { name: 'New dataset' }).first().click();
  await screens.getByLabel('Name', { exact: true }).fill(DATASET);
  await screens.getByRole('button', { name: 'Create dataset' }).click();
  const write = async () => {
    await screens.getByRole('tab', { name: 'Make rows' }).click();
    await screens.getByLabel('Teacher').selectOption(modelId);
    await screens.getByLabel('Questions for each passage, at most').fill('10');
    await screens.getByRole('button', { name: 'Try five passages' }).click();
    await expect(screens.getByRole('region', { name: 'Preview' })).toBeVisible(LONG);
    await screens.getByRole('button', { name: /^Write rows for \d+ passages$/ }).click();
  };
  await write();
  await letModel(screens, 'write');
  await screens.getByRole('link', { name: 'Go on with this step' }).click();
  await write();
  const runs = screens.getByRole('list', { name: 'Runs' });
  await expect(runs.getByText('Done', { exact: true })).toBeVisible(LONG);
});

test('answers that the passage does not support are left out, and a person looks at some', async ({
  screens,
  goTo,
  engine,
}) => {
  const version = await theVersion(engine);
  const before = await allRows(engine, version.id);
  // Every sentence of the made-up rules became one question.
  expect(before.length).toBe(inUse().reduce((sum, it) => sum + questionsIn(it).length, 0));
  const check = async () => {
    await goTo(`/datasets/versions/${version.id}?part=check`);
    await screens.getByLabel('Judge').selectOption(modelId);
    await screens.getByRole('button', { name: `Check ${before.length} rows` }).click();
  };
  await check();
  await letModel(screens, 'judge');
  await check();
  await expect(fact(screens, 'Not checked yet')).toHaveText('0', LONG);
  // The made-up teacher writes some wrong answers, and the check finds exactly those.
  const rows = await allRows(engine, version.id);
  const wrong = rows.filter((it) => it.messages[1]?.content?.includes(INVENTED));
  expect(wrong.length).toBeGreaterThan(0);
  expect(rows.filter((it) => it.check === 'failed').map((it) => it.row_id)).toEqual(
    wrong.map((it) => it.row_id),
  );
  await expect(fact(screens, 'Rejected and left out')).toHaveText(String(wrong.length));

  await goTo(`/datasets/versions/${version.id}?part=review`);
  await screens.getByLabel('How many rows').fill('10');
  await screens.getByRole('button', { name: 'Start the review' }).click();
  const place = screens.getByRole('region', { name: 'Row to review' });
  for (let row = 1; row <= 10; row++) {
    await expect(screens.getByText(`Row ${row} of 10`)).toBeVisible();
    await expect(place.getByText('Question and answer')).toBeVisible();
    await screens.keyboard.press(row === 1 ? 'r' : 'a');
    if (row === 1) {
      await screens.keyboard.press('1');
      await screens.keyboard.press('Enter');
    }
  }
  await expect(screens.getByText('Every row has a decision')).toBeVisible();
});

test('every pair opens the right passage on the right page', async ({ screens, goTo, engine }) => {
  const version = await theVersion(engine);
  const pairs = await Promise.all(
    (await allRows(engine, version.id)).map((row) => aboutPair(engine, version.id, row.row_id)),
  );
  // One planted passage covers two pages. The last test looks at it.
  const others = pairs.filter((it) => !it.path?.endsWith(OVER_TWO_PAGES));
  expect(others.filter((it) => !it.isRight).map((it) => it.words)).toEqual([]);

  // One pair of every kind of file, as the user sees it. The second page, where there is one,
  // because the first could be right by chance.
  const seen = new Map<string, (typeof pairs)[number]>();
  for (const pair of others) if (!seen.has(pair.kind) || pair.page === 2) seen.set(pair.kind, pair);
  expect(seen.size).toBe(HAS_READER ? 5 : 1);
  for (const { question, page, documentId } of seen.values()) {
    await openRow(screens, goTo, version.id, question);
    const passages = screens
      .getByRole('dialog', { name: 'Row' })
      .getByRole('list', { name: 'Passages' });
    await expect(passages).toContainText(`page ${page}`);
    const subject = question.slice('What is '.length, -1);
    await expect(passages.getByRole('blockquote')).toContainText(subject, { ignoreCase: true });
    // The same words stand on that page of the document.
    await goTo(`/sources/documents/${documentId}?page=${page}`);
    await expect(screens.getByText(subject).first()).toBeVisible();
  }
});

test('the numbers add up from the documents to the approved rows', async ({
  screens,
  goTo,
  engine,
}) => {
  const version = await theVersion(engine);
  const { steps, missing } = await unwrap(
    engine.GET('/api/v1/projects/lines/{line_id}/row-steps', {
      params: { path: { line_id: lineId }, query: { version_id: version.id } },
    }),
  );
  expect(missing).toEqual([]);
  let before: (typeof steps)[number] | null = null;
  for (const step of steps) {
    const lost = step.losses.reduce((sum, loss) => sum + loss.count, 0);
    expect(step.start, `${step.title}: what is left and what is lost`).toBe(step.left + lost);
    expect(step.too_many).toBe(0);
    if (before?.unit === step.unit) expect(step.start).toBe(before.left);
    before = step;
  }
  // The same numbers, counted here in another way.
  const rows = await allRows(engine, version.id);
  const approved = rows.filter((it) => it.check === 'passed' && it.review !== 'rejected');
  const documents = steps.filter((it) => it.unit === 'document');
  expect(documents[0]?.start).toBe(company.files.length);
  expect(documents.at(-1)?.left).toBe(inUse().length);
  expect(steps.at(-1)?.start).toBe(rows.length);
  expect(steps.at(-1)?.left).toBe(approved.length);

  // And what the user reads.
  await goTo(`/projects/lines/${lineId}?view=data&version=${version.id}`);
  await screens.getByRole('button', { name: 'Show as table' }).first().click();
  for (const step of steps) {
    const units = `${step.unit}${step.start === 1 ? '' : 's'}`;
    await expect(
      screens.getByRole('gridcell', { name: `${step.left} of ${step.start} ${units} stay` }),
    ).toBeVisible();
  }
});

test('a document changes, and only its pairs are marked', async ({ screens, goTo, engine }) => {
  const source = await theSource(engine);
  const version = await theVersion(engine);
  const rowsOf = async (path: string) => {
    const pairs = await Promise.all(
      (await allRows(engine, version.id)).map((it) => aboutPair(engine, version.id, it.row_id)),
    );
    return pairs.filter((it) => it.path === path).map((it) => it.rowId);
  };
  const { path } = await company.changeDocument();
  const expected = await rowsOf(path);
  expect(expected.length).toBeGreaterThan(0);

  await goTo(`/sources/connections/${source.id}?project=${projectId}`);
  await screens.getByRole('button', { name: 'Sync now' }).click();
  await expect.poll(async () => (await theSource(engine)).last_sync?.counts.changed, LONG).toBe(1);
  await goTo(`/datasets/versions/${version.id}`);
  await expect(
    screens.getByText(`${expected.length} rows come from documents that have changed`),
  ).toBeVisible(LONG);
  await screens.getByRole('button', { name: 'Show these rows' }).click();
  await expect(screens.getByRole('grid', { name: 'Rows' })).toContainText(nameOf(path));
  const { items: marked } = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/rows', {
      params: { path: { version_id: version.id }, query: { flagged: true, limit: 200 } },
    }),
  );
  expect(marked.map((it) => it.row_id).sort()).toEqual(expected.sort());

  // The new version goes the same way again, and only this document.
  const { asked } = await company.report();
  await goTo(`/curation?tab=privacy&project=${projectId}`);
  await finishes(engine, '/api/v1/curation/privacy/summary', () =>
    screens.getByRole('button', { name: 'Check new documents' }).click(),
  );
  await expect(fact(screens, 'Documents checked')).toHaveText(String(readable().length));
  await goTo(`/curation?tab=categories&project=${projectId}`);
  await finishes(engine, '/api/v1/curation/categories', () =>
    screens.getByRole('button', { name: 'Sort all documents' }).click(),
  );
  await expect(fact(screens, 'With a category')).toHaveText(String(readable().length));
  await goTo(`/curation?tab=chunks&project=${projectId}`);
  await expect(fact(screens, 'Documents')).toHaveText(String(inUse().length - 1));
  await screens.getByRole('button', { name: 'Bring up to date' }).click();
  await expect(fact(screens, 'Documents')).toHaveText(String(inUse().length), LONG);
  // The app asks twice about each document, the second time with the categories in reverse order.
  expect((await company.report()).asked.classify).toBe((asked.classify ?? 0) + 2);
});

test('a passage that covers two pages names both', async ({ screens, goTo, engine }) => {
  test.skip(!HAS_READER, `Not run, because ${NO_READER}`);
  const version = await theVersion(engine);
  const pairs = await Promise.all(
    (await allRows(engine, version.id)).map((row) => aboutPair(engine, version.id, row.row_id)),
  );
  const onSecondPage = pairs.find((it) => it.path?.endsWith(OVER_TWO_PAGES) && it.wanted === 2);
  await openRow(screens, goTo, version.id, onSecondPage?.question ?? '');
  await expect(screens.getByRole('dialog', { name: 'Row' })).toContainText(/pages? 1\D+2/);
});

// --- Helpers -------------------------------------------------------------------------------------

/** The number beside a label in a list of facts. */
const fact = (screens: Page, label: string) =>
  screens.locator('dl > div', { has: screens.getByText(label, { exact: true }) }).locator('dd');

const nameOf = (path: string) => path.split('/').pop() ?? '';
const plain = (text: string | null | undefined) => (text ?? '').replace(/\s+/g, ' ');
/** The text up to the planted address, which has to be gone from every passage. */
const withoutAddress = (text: string) => plain(text.split(company.secret_address)[0]);
const filesWith = (fate: Fate) => company.files.filter((it) => it.fate === fate);

/** What the app can read here: everything that is not damaged, and without its reader only text. */
const readable = () =>
  company.files.filter((it) => it.fate !== 'damaged' && (HAS_READER || !it.needs_reader));
/** What the user keeps after the copies are gone. */
const inUse = () => readable().filter((it) => !removed.has(it.path));

/** What the made-up teacher asks about a file: one question for each sentence “The … is ….”. */
const questionsIn = (file: CompanyFile) =>
  file.facts.flatMap(({ text, page }) => {
    const found = /^The (.+?) is (?:now )?.+\.$/.exec(text);
    return found ? [{ text, page, question: `What is the ${found[1]}?` }] : [];
  });

/**
 * Does something that starts slow work, and waits until that work has ended. The numbers on the
 * screen do not say it: they can be the same before and after.
 */
async function finishes(
  engine: EngineClient,
  path: '/api/v1/curation/privacy/summary' | '/api/v1/curation/categories',
  start: () => Promise<void>,
) {
  const newest = async () =>
    (await unwrap(engine.GET(path, { params: { query: { project_id: projectId } } }))).run;
  const before = (await newest())?.id;
  await start();
  await expect
    .poll(async () => {
      const run = await newest();
      return run && run.id !== before ? run.state : 'not started';
    }, LONG)
    .toBe('succeeded');
}

/** Nothing is written or judged until a person lets this model do it (REG-4). */
async function letModel(screens: Page, work: 'write' | 'judge'): Promise<void> {
  await screens.getByRole('link', { name: 'Open “Decisions”' }).click();
  const question = new RegExp(`^Let .+ ${work} training data$`);
  await screens.getByRole('gridcell', { name: question }).click();
  await expect(screens.getByRole('heading', { name: question })).toBeVisible();
  await approve(screens, 'Its licence allows this work.');
}

async function approve(screens: Page, reason: string): Promise<void> {
  await screens.getByRole('radio', { name: 'Approve' }).check();
  await screens.getByLabel('Reason').fill(reason);
  await screens.getByRole('button', { name: 'Save the decision' }).click();
  await expect(screens.getByRole('link', { name: 'Go on with this step' })).toBeVisible();
}

async function theSource(engine: EngineClient) {
  const { items } = await unwrap(
    engine.GET('/api/v1/sources/connections', { params: { query: { project_id: projectId } } }),
  );
  const source = items.find((it) => it.name === SOURCE);
  if (!source) throw new Error('the source is not there');
  return source;
}

async function theVersion(engine: EngineClient) {
  const { items } = await unwrap(
    engine.GET('/api/v1/datasets/versions', { params: { query: { line_id: lineId } } }),
  );
  const version = items.find((it) => it.dataset_name === DATASET);
  if (!version) throw new Error('the dataset is not there');
  return version;
}

async function allDocuments(engine: EngineClient) {
  const found: Schemas['Document'][] = [];
  for (let cursor: string | null = null; ; ) {
    const page: { items: Schemas['Document'][]; next_cursor?: string | null } = await unwrap(
      engine.GET('/api/v1/sources/documents', {
        params: { query: { project_id: projectId, limit: 100, cursor } },
      }),
    );
    found.push(...page.items);
    cursor = page.next_cursor ?? null;
    if (cursor === null) return found;
  }
}

/** Looks for a question in the dataset, as a user does, and opens its row. */
async function openRow(
  screens: Page,
  goTo: (path: string) => Promise<void>,
  versionId: string,
  question: string,
) {
  await goTo('/datasets');
  await goTo(`/datasets/versions/${versionId}`);
  await screens.getByLabel('Search rows').fill(question);
  await screens.getByRole('gridcell', { name: question, exact: true }).click();
}

/** Whether a pair names the passage and the page where its sentence stands. */
async function aboutPair(engine: EngineClient, versionId: string, rowId: string) {
  const { row, passages } = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/rows/{row_id}', {
      params: { path: { version_id: versionId, row_id: rowId } },
    }),
  );
  const [passage] = passages;
  const question = row.messages[0]?.content ?? '';
  const file = inUse().find((it) => it.path === `${passage?.folder}/${passage?.document_name}`);
  const source = file && questionsIn(file).find((it) => it.question === question);
  return {
    rowId,
    question,
    path: file?.path,
    documentId: passage?.document_id ?? '',
    page: passage?.page ?? null,
    wanted: source?.page,
    kind: file?.is_scan ? 'scan' : (file?.path.split('.').pop() ?? ''),
    words: `${question} ${file?.path}, page ${passage?.page} and not ${source?.page}`,
    isRight:
      passages.length === 1 &&
      source !== undefined &&
      plain(passage?.chunk_text).includes(withoutAddress(source.text)) &&
      passage?.page === source.page,
  };
}

async function allRows(engine: EngineClient, versionId: string) {
  const found: Schemas['DatasetRowView'][] = [];
  for (let cursor: string | null = null; ; ) {
    const page: { items: Schemas['DatasetRowView'][]; next_cursor?: string | null } = await unwrap(
      engine.GET('/api/v1/datasets/versions/{version_id}/rows', {
        params: { path: { version_id: versionId }, query: { limit: 200, cursor } },
      }),
    );
    found.push(...page.items);
    cursor = page.next_cursor ?? null;
    if (cursor === null) return found;
  }
}

/** What a user does once, in the settings, before any project: the proxy and the models. */
async function prepare(engine: EngineClient): Promise<void> {
  await unwrap(
    engine.PATCH('/api/v1/security/network-settings', {
      body: { proxy: company.address, certificate_file: company.certificate },
    }),
  );
  const models = await unwrap(
    engine.GET('/api/v1/catalogue/models', {
      params: { query: { licence: ['Apache-2.0'], use: ['chat'] } },
    }),
  );
  const chat = models.items[0];
  if (!chat) throw new Error('the catalogue has no chat model under Apache-2.0');
  modelId = chat.id;
  await unwrap(
    engine.POST('/api/v1/llm/connections', {
      body: {
        name: 'Made-up model server',
        kind: 'compatible',
        base_url: `${company.address}/v1`,
        max_parallel: 8,
        models: [
          { model_id: chat.id, service_name: 'made-up-model' },
          { model_id: 'qwen3-embedding-0.6b', service_name: 'made-up-vectors' },
        ],
        session_only: false,
        allow_address: true,
        internal: true,
      },
    }),
  );
  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: 'Scenario 1', business_unit: 'Made-up rules', owner_name: 'Made-up owner' },
    }),
  );
  projectId = project.id;
  const line = await unwrap(
    engine.POST('/api/v1/projects/{project_id}/lines', {
      params: { path: { project_id: projectId } },
      body: {
        name: 'Questions about our rules',
        task_description: 'Answers questions of employees about the rules.',
        owner_name: 'Made-up owner',
      },
    }),
  );
  lineId = line.id;
}
