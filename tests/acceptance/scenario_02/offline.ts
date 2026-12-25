/** The engine of scenario 2, which has no network, and what its tests look up. See `engine.py`. */
import { mkdtempSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import { expect, unwrap } from '../support/app';
import { type OwnEngine, withEngine } from '../support/own-engine';
import type { Locator, Page } from '../support/playwright.mjs';

export { expect, unwrap };

// `engine.py` writes there what it knows about the network.
process.env.NX_OFFLINE_LOG ??= path.join(mkdtempSync(path.join(tmpdir(), 'nx-offline-')), 'log');
export const LOG = process.env.NX_OFFLINE_LOG;

export const FILES = process.env.NX_OFFLINE_FILES ?? '';
export const NO_FILES =
  'needs the models and the add-on packs as files: set NX_OFFLINE_FILES, see scenario_02/README.md';
export const PLUGGED_IN =
  'this computer has a network. Turn it off first, see scenario_02/README.md';

const inside = withEngine(new URL('engine.py', import.meta.url), {
  "the browser's own knowledge of the network":
    'only the engine and its programs lose the network, so the test tells the browser that there is none',
});

/** The made-up files of this scenario. */
export const sample = (name: string) =>
  fileURLToPath(new URL(`documents/SAMPLE ${name}`, import.meta.url));

/** What each document is about, and the category that it belongs to. */
const PLACES = new Map([
  ['course', 'Courses: courses and learning'],
  ['equipment', 'Equipment: laptops and other devices'],
  ['holiday', 'Holidays: days off work'],
  ['meal', 'Meals: food on a journey and with customers'],
  ['parking', 'Parking: the garage and places for cars'],
  ['travel', 'Travel: journeys, hotels, trains and cars'],
]);
export const documents = [...PLACES.keys()].map((it) => sample(`${it} rules.txt`));

/** Every address that the screens asked for. */
export const askedByScreens = new Set<string>();

export const test = inside.extend({
  screens: async ({ screens }, use) => {
    screens.on('request', (request) => askedByScreens.add(new URL(request.url()).host));
    await screens.addInitScript(() => {
      Object.defineProperty(Navigator.prototype, 'onLine', { get: () => false });
    });
    await screens.reload();
    await use(screens);
  },
});

export interface Network {
  /** The networks that lead out of this computer. */
  networks: string[];
  /** How often a program tried to get out. Null where the system does not count it. */
  attempts: number | null;
}

/** `knock` lets a program try to get out first, to show that the count works. */
export async function network(own: OwnEngine, order: 'look' | 'knock' = 'look'): Promise<Network> {
  await own.order(order);
  return JSON.parse(await readFile(LOG, 'utf8')) as Network;
}

/** The number or word beside a label in a list of facts. */
export function fact(place: Page | Locator, label: string): Locator {
  const page = 'page' in place ? place.page() : place;
  return place.locator('dl > div', { has: page.getByText(label, { exact: true }) }).locator('dd');
}

interface File {
  name: string;
  mimeType: string;
  buffer: Buffer;
}

interface App {
  screens: Page;
  goTo: (path: string) => Promise<void>;
}

/** Adds the first files of a project, and waits until the app has read them. */
export async function addFiles(
  { screens, goTo }: App,
  projectId: string,
  files: string[] | File[],
): Promise<void> {
  await goTo(`/sources?project=${projectId}`);
  await expect(screens.getByText('No sources yet')).toBeVisible();
  const chooser = screens.waitForEvent('filechooser');
  await screens.getByRole('button', { name: 'Choose files' }).click();
  await (await chooser).setFiles(files);
  const ready = `${files.length} of ${files.length}`;
  await expect(screens.getByRole('gridcell', { name: ready, exact: true })).toBeVisible();
}

/**
 * From documents to passages: checks them for personal data, sorts them into categories, and cuts them. Returns how
 * many a person had to sort, because `model` is not sure about each one. Without a model, a person sorts all of them.
 */
export async function makePassages(
  { screens, goTo }: App,
  projectId: string,
  model: string | null,
  timeout: number,
): Promise<number> {
  const all = String(documents.length);
  await goTo(`/curation?tab=privacy&project=${projectId}`);
  await screens.getByRole('button', { name: /^Check (all|new) documents$/ }).click();
  await expect(fact(screens, 'Documents checked')).toHaveText(all);

  await goTo(`/curation/categories?project=${projectId}`);
  const list = [...PLACES.values()].join('\n');
  await screens.getByLabel('A whole list, one category in each line').fill(list);
  await screens.getByRole('button', { name: 'Add the list' }).click();
  await expect(screens.getByRole('gridcell', { name: 'Equipment', exact: true })).toBeVisible();
  if (model) {
    await screens.getByLabel('Model', { exact: true }).selectOption({ label: model });
    await screens.getByRole('button', { name: 'Save the model and the limit' }).click();
    await expect(screens.getByText('Choose a model below first.')).toBeHidden();
  }
  await goTo(`/curation?tab=categories&project=${projectId}`);
  await screens.getByRole('button', { name: 'Sort all documents' }).click();
  const byHand = await sortTheRest(screens, timeout);

  await goTo(`/curation?tab=chunks&project=${projectId}`);
  await screens.getByRole('button', { name: 'Cut all documents' }).click();
  await expect(fact(screens, 'Documents')).toHaveText(all);
  return byHand;
}

/** Does what a user does with the documents that the model was not sure about. */
async function sortTheRest(screens: Page, timeout: number): Promise<number> {
  const count = async (label: string) =>
    Number.parseInt(await fact(screens, label).innerText(), 10);
  let open = 0;
  await expect(async () => {
    open = await count('Waiting for a person');
    expect((await count('With a category')) + open).toBe(documents.length);
  }).toPass({ timeout });
  const waiting = screens.getByRole('grid', { name: 'Sorted documents' }).getByRole('row');
  for (let left = open; left > 0; left--) {
    // One more, for the headers. The document from the round before has gone then.
    await expect(waiting).toHaveCount(left + 1);
    const words = await waiting.nth(1).innerText();
    const [name, category = ''] =
      [...PLACES].find(([word]) => words.includes(`SAMPLE ${word} rules.txt`)) ?? [];
    await waiting.nth(1).dblclick();
    const panel = screens.getByRole('dialog', { name: `SAMPLE ${name} rules.txt` });
    const [label = ''] = category.split(':');
    await panel.getByLabel('Category', { exact: true }).selectOption({ label });
    await panel.getByRole('button', { name: 'Put here' }).click();
    await expect(panel).toHaveCount(0);
  }
  await expect(fact(screens, 'With a category')).toHaveText(String(documents.length));
  return open;
}

/** Everything that the app connected to or refused, newest first, without its own programs. */
export async function connections(engine: EngineClient): Promise<Schemas['ConnectionView'][]> {
  const { items } = await unwrap(
    engine.GET('/api/v1/security/connections', { params: { query: { limit: 200 } } }),
  );
  return items.filter((it) => it.purpose !== 'local_process');
}

/** “New training” does not offer a model that came from a folder or a server yet (#14), so the API starts it. */
export async function startTraining(
  engine: EngineClient,
  line: { id: string; projectId: string; datasetId: string },
  model_id: string,
): Promise<{ id: string }> {
  const choices = {
    project_id: line.projectId,
    line_id: line.id,
    name: 'SAMPLE training',
    candidates: [{ model_id }],
    stages: [{ dataset_version_id: line.datasetId, settings: { epochs: 1 } }],
  } as unknown as Schemas['LaunchChoices'];
  const plan = await unwrap(engine.POST('/api/v1/training/plan', { body: choices }));
  if (plan.blocked) throw new Error(plan.blocked.detail);
  const confirmed = plan.candidates.flatMap((it) => it.digest ?? []);
  const confirmed_unusual = plan.candidates.flatMap((it) => it.unusual.map((one) => one.field));
  return unwrap(
    engine.POST('/api/v1/training/launches', { body: { choices, confirmed, confirmed_unusual } }),
  );
}

export async function rowsOf(engine: EngineClient, version_id: string) {
  const { items } = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}/rows', {
      params: { path: { version_id }, query: { limit: 200 } },
    }),
  );
  return items;
}

/** Follows the link of a step that needs a decision, and says yes. `question` is the title of the decision. */
export async function sayYes(screens: Page, question: RegExp, reason: string): Promise<void> {
  await screens.getByRole('link', { name: 'Open “Decisions”' }).click();
  await decide(screens, question, reason);
}

/** Says yes to a question on the page “Decisions”, which is open. */
export async function decide(screens: Page, question: RegExp, reason: string): Promise<void> {
  await screens.getByRole('row', { name: question }).dblclick();
  await screens.getByRole('radio', { name: 'Approve' }).check();
  await screens.getByLabel('Reason').fill(reason);
  await screens.getByRole('button', { name: 'Save the decision' }).click();
  await expect(screens.getByText(/Approved/).first()).toBeVisible();
}

/**
 * Lets a model write rows on the page “Make rows”. The first try asks a person for a decision about this model. The
 * second one finds the answers of the first preview, so nothing is paid or waited for twice.
 */
export async function writeRows(
  screens: Page,
  teacher: string,
  works: RegExp | string,
  timeout: number,
): Promise<void> {
  const tab = screens.getByRole('tab', { name: 'Make rows' });
  await tab.click();
  const version = screens.url();
  const start = async () => {
    await tab.click();
    await screens.getByLabel('Teacher').selectOption({ label: teacher });
    // The user reads before the run if it needs a connection.
    await expect(screens.getByText(works, { exact: true })).toBeVisible();
    await screens.getByRole('button', { name: 'Try five passages' }).click();
    const write = screens.getByRole('button', { name: /^Write rows for \d+ passages$/ });
    await expect(write).toBeEnabled({ timeout });
    await write.click();
  };
  await start();
  await sayYes(screens, /^Let .* write training data/, 'Sample: its licence allows it');
  await screens.goto(version);
  await start();
}

/** Accepts every row with the keyboard, splits the rows by document, and freezes the version. */
export async function reviewAndFreeze(
  { screens, goTo }: App,
  engine: EngineClient,
  id: string,
): Promise<void> {
  await goTo(`/datasets/versions/${id}?part=review`);
  await screens.getByRole('button', { name: 'Start the review' }).click();
  const rows = await rowsOf(engine, id);
  const row = screens.getByRole('region', { name: 'Row to review' });
  for (let place = 1; place <= rows.length; place++) {
    await expect(screens.getByText(`Row ${place} of ${rows.length}`)).toBeVisible();
    await expect(row).toBeFocused();
    await screens.keyboard.press('a');
  }
  await expect(screens.getByText('Every row has a decision')).toBeVisible();

  await goTo(`/datasets/versions/${id}?part=split`);
  // Six documents, and one or two of them are for the test. A training needs ten rows.
  await screens.getByLabel('Training', { exact: true }).fill('75');
  await screens.getByLabel('Validation', { exact: true }).fill('0');
  await screens.getByLabel('Test', { exact: true }).fill('25');
  await screens.getByRole('button', { name: 'Split rows' }).click();
  await expect(screens.getByText('The rows are split.')).toBeAttached();
  const { version } = await unwrap(
    engine.GET('/api/v1/datasets/versions/{version_id}', { params: { path: { version_id: id } } }),
  );
  expect(version.rows_by_split.test).toBeGreaterThan(0);
  await screens.getByRole('button', { name: 'Check again' }).click();
  await expect(screens.getByText('No open overlap')).toBeVisible();
  await screens.getByRole('button', { name: 'Freeze version' }).click();
  const question = screens.getByRole('alertdialog', { name: /^Freeze / });
  await question.getByRole('button', { name: 'Freeze version' }).click();
  await expect(screens.getByRole('button', { name: 'Start a new draft' })).toBeVisible();
}
