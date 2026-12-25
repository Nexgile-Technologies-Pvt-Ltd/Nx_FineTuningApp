/** Scenario 11: from a mark in a chart to the passage in the document behind it, and back (#214). */
import { expect, unwrap } from '../support/app';
import { withEngine } from '../support/own-engine';
import type { Locator, Page } from '../support/playwright.mjs';
import { BLIND, IMPORTED, type Prepared, prepare } from './documents';

const test = withEngine(new URL('engine.py', import.meta.url), {
  models: 'they answer with the sentence of the document, except where a version should be wrong',
  training: 'it needs a graphics card, so a made-up program takes its place',
  evaluation: 'a test case from a dataset does not keep its passage yet, so the scenario adds it',
  ...(process.env.NX_DOCUMENT_READER
    ? {}
    : { 'document reader': 'a small one takes the lines out of the made-up PDFs' }),
});
test.describe.configure({ mode: 'serial', timeout: 90_000 });

let made: Prepared;
/** A category whose cases came from the documents, and where each version gets one case wrong. */
let category = '';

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
  category = names.find((name) => ![BLIND, IMPORTED].includes(name)) ?? '';
  expect(category).not.toBe('');
});

// --- Three charts, with the mouse and with the keyboard -------------------------------------------

/** A chart, and what a user opens on the way from it to the passage. */
interface Trail {
  chart: string;
  /** Where the chart stands. */
  path: () => string;
  /** The mark, as the app reads it out. */
  mark: () => RegExp;
  /** After the mark: each thing that the user opens, in this order. */
  open: Array<(screens: Page) => Locator>;
}

const inDocument = (screens: Page) =>
  screens.getByRole('button', { name: 'Show it in the document' });
const failed = (screens: Page) =>
  screens
    .getByRole('grid', { name: `Cases of “${category}”` })
    .getByRole('row')
    .filter({ hasText: 'Failed' })
    .first();

const FROM_TESTS: Trail[] = [
  {
    chart: 'slice-scores',
    path: () => `/evaluation/runs/${made.runId}`,
    mark: () => new RegExp(`^${category}, `),
    open: [failed, inDocument],
  },
  {
    chart: 'case-changes',
    path: () => `/evaluation/runs/${made.runId}?tab=cases`,
    mark: () => new RegExp(`^${category}, Broken: `),
    open: [failed, inDocument],
  },
];

for (const how of ['mouse', 'keyboard'] as const) {
  for (const trail of FROM_TESTS) {
    test(`from “${trail.chart}” to the passage and back, with the ${how}`, async ({
      screens,
      goTo,
    }) => {
      await goTo(trail.path());
      const before = await stateOf(screens, trail.chart);
      await openMark(screens, trail.chart, trail.mark(), how);
      for (const next of trail.open) await open(screens, next(screens), how);
      // The mark and what followed: that is all the user did.
      expect(1 + trail.open.length).toBeLessThanOrEqual(3);

      // The newest version is wrong about a share on the second page, see `engine.py`.
      const panel = screens.getByRole('dialog', { name: /\.pdf$/ });
      await expect(panel.getByText('Page 2', { exact: true })).toBeVisible();
      const marked = panel.locator('mark');
      await expect(marked).toHaveCount(1);
      await expect(marked).toBeInViewport();
      const question = await questionOf(screens);
      await expect(marked).toContainText(`${question} is `);

      await screens.keyboard.press('Escape');
      await expect(panel).toBeHidden();
      await screens.goBack();
      expect(await stateOf(screens, trail.chart)).toEqual(before);
    });
  }
}

// --- Helpers ----------------------------------------------------------------------------------------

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
  await expect(screens.getByRole('dialog', { name: 'The rows behind this mark' })).toBeVisible();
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

/** "What is the indigo garden share in the archive procedure 03b?" without the question. */
async function questionOf(screens: Page): Promise<string> {
  const text = await screens
    .locator('.ev-text', { hasText: /^What is the / })
    .first()
    .innerText();
  return `The ${text.slice('What is the '.length, -1)}`;
}
