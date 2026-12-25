/** Scenario 11: from a mark in a chart to the passage in the document behind it, and back (#214). */
import type { EngineClient } from '../../../packages/api-client/src/index';
import { expect, unwrap } from '../support/app';
import { withEngine } from '../support/own-engine';
import type { Locator, Page } from '../support/playwright.mjs';
import {
  BLIND,
  deleteAtTheSource,
  documentsOf,
  IMPORTED,
  type Prepared,
  prepare,
} from './documents';

const test = withEngine(new URL('engine.py', import.meta.url), {
  models: 'they answer with the sentence of the document, except where a version should be wrong',
  training: 'it needs a graphics card, so a made-up program takes its place',
});
test.describe.configure({ mode: 'serial', timeout: 45_000 });

let made: Prepared;
/** The departments whose documents gave the test cases. In each, a version gets some cases wrong. */
let categories: string[] = [];

test('documents become a dataset, tests, and two versions with results', async ({
  engine,
  own,
}) => {
  made = await prepare(engine, own);
  const { run } = await unwrap(
    engine.GET('/api/v1/evaluation/runs/{run_id}', { params: { path: { run_id: made.runId } } }),
  );
  const names = run.slices.map((slice) => slice.name);
  expect(names).toEqual(expect.arrayContaining([BLIND, IMPORTED]));
  categories = names.filter((name) => ![BLIND, IMPORTED].includes(name));
  expect(categories.length).toBeGreaterThan(1);
});

// --- From charts to the passage and back, with the mouse and with the keyboard -----------------------

/** A chart, and what a user opens on the way from it to the passage. */
interface Trail {
  chart: string;
  /** Where the chart stands. */
  path: () => string;
  /** The mark, as the app reads it out. */
  mark: () => RegExp;
  /** After the mark: each thing that the user opens, in this order. */
  open: Array<(screens: Page) => Locator>;
  /** Where the passage stands as text, one step before the document. */
  stored?: string;
  /** What the user sees at the end. */
  arrives: (screens: Page, stored: string, engine: EngineClient) => Promise<void>;
  /** How often "Back" leads to the chart again. */
  back: number;
}

const behind = (screens: Page) =>
  screens.getByRole('dialog', { name: 'The rows behind this mark' });
const inDocument = (screens: Page) =>
  screens.getByRole('button', { name: 'Show it in the document' });
const casesOf = (screens: Page, slice: string) =>
  screens.getByRole('grid', { name: `Cases of “${slice}”` }).getByRole('row');
const failed = (screens: Page) =>
  casesOf(screens, categories[0] ?? '')
    .filter({ hasText: 'Failed' })
    .first();

/** The newest version is wrong about a share on the second page, see `engine.py`. */
async function seesTheMarkedPassage(screens: Page, stored: string): Promise<void> {
  const panel = screens.getByRole('dialog', { name: /\.pdf$/ });
  await expect(panel.getByText('Page 2', { exact: true })).toBeVisible();
  const marked = panel.locator('mark');
  await expect(marked).toHaveCount(1);
  await expect(marked).toBeInViewport();
  await expect(marked).toContainText(`${await subjectOf(screens)} is `);
  expect(words(await marked.innerText())).toBe(words(stored));
}

const TRAILS: Trail[] = [
  {
    chart: 'slice-scores',
    path: () => `/evaluation/runs/${made.runId}`,
    mark: () => new RegExp(`^${categories[0]}, `),
    open: [failed, inDocument],
    stored: '.ev-passage .ev-text',
    arrives: seesTheMarkedPassage,
    back: 1,
  },
  {
    chart: 'case-changes',
    path: () => `/evaluation/runs/${made.runId}?tab=cases`,
    mark: () => new RegExp(`^${categories[0]}, Broken: `),
    open: [failed, inDocument],
    stored: '.ev-passage .ev-text',
    arrives: seesTheMarkedPassage,
    back: 1,
  },
  {
    chart: 'chunk-sizes',
    path: () => `/curation?tab=chunks&project=${made.line.projectId}`,
    mark: () => /, Chunks: [1-9]/,
    open: [
      (screens) => behind(screens).getByRole('grid', { name: 'Chunks' }).getByRole('row').nth(1),
    ],
    arrives: async (screens, _, engine) => {
      const panel = screens.getByRole('dialog', { name: /^Chunk \d+ of .*\.pdf$/ });
      const marked = panel.locator('mark');
      await expect(marked).toBeInViewport();
      const [, file = '', number = ''] =
        /, (.*\.pdf)\s+Place\s+page (\d)/.exec(await panel.innerText()) ?? [];
      const page = await textOfPage(engine, file, Number(number));
      const passage = words(await marked.innerText());
      expect(passage.length).toBeGreaterThan(100);
      expect(page).toContain(passage);
    },
    back: 0,
  },
  {
    chart: 'row-lengths',
    path: () =>
      `/projects/lines/${made.line.id}?view=data&version=${made.line.datasetId}&model=${made.modelId}&limit=20`,
    mark: () => /: [1-9]\d*$/,
    open: [
      (screens) => screens.getByRole('link', { name: /^Row \d+$/ }).first(),
      (screens) => screens.getByRole('link', { name: 'Open the document at this place' }).first(),
    ],
    stored: 'li:has(a:text("Open the document at this place")) blockquote',
    arrives: async (screens, stored) => {
      await expect(screens).toHaveURL(/#\/sources\/documents\//);
      const number = new URL(screens.url().replace('#/', '')).searchParams.get('page');
      await expect(screens.getByRole('img', { name: `Page ${number} of ` })).toBeVisible();
      const text = screens.getByRole('region', { name: `Text of page ${number}` });
      const parts = async (which: string): Promise<string[]> =>
        (await text.locator(`.sources-passage${which} .sources-passage-text`).allInnerTexts()).map(
          words,
        );
      await expect(text.locator('.sources-passage[data-chosen]').first()).toBeInViewport();
      const marked = await parts('[data-chosen]');
      for (const part of marked) expect(words(stored)).toContain(part);
      for (const part of await parts(':not([data-chosen])')) {
        expect(words(stored)).not.toContain(part);
      }
      // The picture of the page has a frame around the same parts.
      const frames = screens.locator('.sources-place[data-chosen]');
      await expect(frames).toHaveCount(marked.length);
      await expect(frames.first()).toBeInViewport();
    },
    back: 2,
  },
];

for (const how of ['mouse', 'keyboard'] as const) {
  for (const trail of TRAILS) {
    test(`from “${trail.chart}” to the passage and back, with the ${how}`, async ({
      engine,
      screens,
      goTo,
    }) => {
      await goTo(trail.path());
      const before = await stateOf(screens, trail.chart);
      await openMark(screens, trail.chart, trail.mark(), how);
      let stored = '';
      for (const next of trail.open) {
        const isLast = next === trail.open.at(-1);
        if (isLast && trail.stored)
          stored = await screens.locator(trail.stored).first().innerText();
        await open(screens, next(screens), how);
      }
      // The mark and what followed: that is all the user did.
      expect(1 + trail.open.length).toBeLessThanOrEqual(3);
      await trail.arrives(screens, stored, engine);

      await goBack(screens, trail.back);
      expect(await stateOf(screens, trail.chart)).toEqual(before);
    });
  }
}

// --- Marks without a way to a passage --------------------------------------------------------------

test('a mark of the blind part opens no case', async ({ screens, goTo }) => {
  await goTo(`/evaluation/runs/${made.runId}`);
  await openMark(screens, 'slice-scores', new RegExp(`^${BLIND}, `), 'keyboard');
  const panel = behind(screens);
  await expect(panel).toContainText(
    '3 of these 3 cases are blind. They count, and nobody can open them.',
  );
  await expect(panel).toContainText('All of them are blind.');
  await expect(casesOf(screens, BLIND)).toHaveCount(0);
  await expect(panel).not.toContainText('What is ');
});

test('the way ends at a case without a passage, and says so', async ({ screens, goTo }) => {
  await goTo(`/evaluation/runs/${made.runId}`);
  await openMark(screens, 'slice-scores', new RegExp(`^${IMPORTED}, `), 'keyboard');
  await open(screens, casesOf(screens, IMPORTED).nth(1), 'keyboard');
  await expect(screens.getByRole('heading', { name: 'Answers side by side' })).toBeVisible();
  await expect(screens.getByText('No source passage is stored with this case.')).toBeVisible();
  await expect(inDocument(screens)).toHaveCount(0);
});

test('a case keeps its passage when the document is deleted', async ({ engine, screens, goTo }) => {
  const openCase = async (slice: string) => {
    await goTo(`/evaluation/runs/${made.runId}`);
    await openMark(screens, 'slice-scores', new RegExp(`^${slice}, `), 'mouse');
    await casesOf(screens, slice).nth(1).click();
    const file = (await screens.locator('.ev-passage .nx-hint').innerText()).split(',')[0] ?? '';
    return {
      document: await documentNamed(engine, file),
      passage: await screens.locator('.ev-passage .ev-text').innerText(),
      panel: screens.getByRole('dialog', { name: file }),
    };
  };

  // Somebody deletes the file in the folder. The app keeps the versions that it has read.
  const { document, passage, panel } = await openCase(categories[0] ?? '');
  await deleteAtTheSource(engine, made.folder, document.name);
  expect((await documentNamed(engine, document.name)).state).toBe('deleted');
  await inDocument(screens).click();
  await expect(panel.locator('mark')).toHaveText(passage, { useInnerText: true });
  await expect(panel).toContainText('This document was deleted at its source.');
  await screens.keyboard.press('Escape');

  // Somebody deletes for good what the app has read of another document.
  const other = await openCase(categories[1] ?? '');
  await unwrap(
    engine.DELETE('/api/v1/curation/privacy/documents/{document_id}/original', {
      params: { path: { document_id: other.document.id } },
    }),
  );
  await inDocument(screens).click();
  await expect(other.panel.getByText('The document cannot be opened now')).toBeVisible();
  await expect(other.panel).toContainText('The passage was copied when the test case was made');
  await expect(other.panel.locator('.ev-text')).toHaveText(other.passage, { useInnerText: true });
});

test('a row says that its document was deleted, and still shows the passage', async ({
  engine,
  screens,
  goTo,
}) => {
  const { path, chart, mark, open: way } = TRAILS.find((it) => it.chart === 'row-lengths') as Trail;
  await goTo(path());
  await openMark(screens, chart, mark(), 'mouse');
  await open(screens, (way[0] as Trail['open'][number])(screens), 'mouse');
  const step = screens.locator('li', { has: screens.locator('blockquote') }).first();
  const file = /[\w ]+\.pdf/.exec(await step.innerText())?.[0]?.trim() ?? '';
  const passage = await step.locator('blockquote').innerText();
  await deleteAtTheSource(engine, made.folder, file);
  await screens.reload();
  await expect(step).toContainText('This document was deleted at its source.');
  await expect(step.locator('blockquote')).toHaveText(passage, { useInnerText: true });
});

// --- Helpers ----------------------------------------------------------------------------------------

/** The words alone, because lines may break at other places. */
const words = (text: string) => text.split(/\s+/).join(' ').trim();

async function documentNamed(engine: EngineClient, name: string) {
  const found = (await documentsOf(engine, made.line.projectId)).find((it) => it.name === name);
  if (!found) throw new Error(`No document ${name}`);
  return found;
}

async function textOfPage(engine: EngineClient, name: string, number: number): Promise<string> {
  const { id: document_id } = await documentNamed(engine, name);
  const { text } = await unwrap(
    engine.GET('/api/v1/sources/documents/{document_id}/pages/{number}', {
      params: { path: { document_id, number } },
    }),
  );
  return words(text);
}

/** What a user recognises a chart by: its place, its words, and its marks. */
async function stateOf(screens: Page, chart: string) {
  const figure = screens.locator(`[data-chart="${chart}"]`);
  const plot = figure.getByRole('listbox');
  await expect(plot).toBeVisible();
  await plot.focus();
  await screens.keyboard.press('Home');
  const marks = await plot.getByRole('option').getAttribute('aria-setsize');
  return {
    address: await screens.evaluate(() => window.location.hash),
    words: await figure.locator('figcaption').innerText(),
    source: await figure.getByRole('list', { name: 'Where the numbers come from' }).innerText(),
    marks,
  };
}

/** Goes to a mark as a user does, and opens it. */
async function openMark(screens: Page, chart: string, mark: RegExp, how: 'mouse' | 'keyboard') {
  const figure = screens.locator(`[data-chart="${chart}"]`);
  const plot = figure.getByRole('listbox');
  const option = plot.getByRole('option');
  if (how === 'keyboard') await tabTo(screens, plot);
  else await plot.focus();
  await screens.keyboard.press('Home');
  // The arrows go along the categories, and with several series also across them.
  for (const [along, across] of [
    ['ArrowDown', 'ArrowRight'],
    ['ArrowRight', 'ArrowUp'],
  ] as const) {
    if (await reach(screens, option, mark, along, across)) break;
  }
  await expect(option).toHaveText(mark);
  if (how === 'keyboard') await screens.keyboard.press('Enter');
  else {
    const place = await figure.locator('.nx-chart-ring').boundingBox();
    if (!place) throw new Error('The mark has no place.');
    await screens.mouse.click(place.x + place.width / 2, place.y + place.height / 2);
  }
  await expect(behind(screens)).toBeVisible();
}

async function reach(
  screens: Page,
  option: Locator,
  mark: RegExp,
  along: string,
  across: string,
): Promise<boolean> {
  await screens.keyboard.press('Home');
  const count = Number(await option.getAttribute('aria-setsize'));
  for (let series = 0; series < 4; series += 1) {
    for (let step = 0; step <= count; step += 1) {
      if (mark.test((await option.textContent()) ?? '')) return true;
      await screens.keyboard.press(along);
    }
    await screens.keyboard.press('Home');
    for (let turn = 0; turn <= series; turn += 1) await screens.keyboard.press(across);
  }
  return false;
}

/** With the keyboard, the tab key goes from one thing to the next, as for a user without a mouse. */
async function tabTo(screens: Page, wanted: Locator): Promise<void> {
  await expect(wanted).toBeVisible();
  const isThere = () => wanted.evaluate((it) => it === document.activeElement);
  for (let presses = 0; presses < 80; presses += 1) {
    if (await isThere()) return;
    await screens.keyboard.press('Tab');
  }
  throw new Error('The tab key does not reach it.');
}

async function open(screens: Page, wanted: Locator, how: 'mouse' | 'keyboard'): Promise<void> {
  if (how === 'mouse') {
    await wanted.click();
    return;
  }
  // One row of a table takes the tab key, and the arrows go to the others.
  if ((await wanted.getAttribute('role')) === 'row') {
    const table = wanted.locator('xpath=ancestor::*[@role="grid"]');
    await tabTo(screens, table.locator('[role="row"][tabindex="0"]'));
    for (let presses = 0; presses < 40; presses += 1) {
      if (await wanted.evaluate((it) => it === document.activeElement)) break;
      await screens.keyboard.press('ArrowDown');
    }
    await expect(wanted).toBeFocused();
  } else {
    await tabTo(screens, wanted);
  }
  await screens.keyboard.press('Enter');
}

/** Closes the panel, and goes back like the user of a browser or of the window. */
async function goBack(screens: Page, times: number): Promise<void> {
  const panels = screens.getByRole('dialog');
  for (let left = await panels.count(); left > 0; left -= 1) {
    await screens.keyboard.press('Escape');
    await expect(panels).toHaveCount(left - 1);
  }
  for (let time = 0; time < times; time += 1) {
    await screens.goBack();
  }
}

/** What the open case asks about, for example "The indigo garden share in the archive procedure 03b". */
async function subjectOf(screens: Page): Promise<string> {
  const text = await screens
    .locator('.ev-text', { hasText: /^What is the / })
    .first()
    .innerText();
  return `The ${text.slice('What is the '.length, -1)}`;
}
