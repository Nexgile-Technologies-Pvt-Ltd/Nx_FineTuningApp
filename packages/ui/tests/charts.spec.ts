import { readFile } from 'node:fs/promises';

import { expect, type Locator, type Page, test } from '@playwright/test';

import { getPalette } from '../src/charts/palette';
import { expectAccessible, expectNothingCutOff } from './helpers';

const KINDS = [
  'sample-loss',
  'row-lengths',
  'row-steps',
  'sample-memory',
  'slice-scores',
  'case-changes',
  'quality-cost',
] as const;

const chartIn = (page: Page, id: string) => page.locator(`[data-chart="${id}"]`);
const plotOf = (chart: Locator) => chart.getByRole('listbox');
const markOf = (chart: Locator) => plotOf(chart).getByRole('option');

async function openCharts(page: Page, section = 'charts', more = ''): Promise<void> {
  await page.goto(`/?only=${section}${more}`);
  await expect(page.locator('.nx-chart canvas').last()).toBeVisible();
}

test.describe('accessibility checks of the charts', () => {
  for (const theme of ['light', 'dark'] as const) {
    for (const section of ['charts', 'chart-corners', 'timeline', 'comparisons', 'layers']) {
      test(`${section}, ${theme} theme`, async ({ page }) => {
        await openCharts(page, section, `&theme=${theme}`);
        await expectAccessible(page);
      });
    }
  }

  test('as tables', async ({ page }) => {
    await openCharts(page);
    for (const button of await page.getByRole('button', { name: 'Show as table' }).all()) {
      // Each press takes the first one away.
      await page.getByRole('button', { name: 'Show as table' }).first().click();
      void button;
    }
    await expect(page.getByRole('grid')).toHaveCount(KINDS.length);
    await expectAccessible(page);
  });
});

for (const id of KINDS) {
  test(`every mark is reached and opened with the keyboard: ${id}`, async ({ page }) => {
    await openCharts(page);
    const chart = chartIn(page, id);
    const mark = markOf(chart);
    const dialog = page.locator('dialog[open]');
    await plotOf(chart).focus();
    const size = Number(await mark.getAttribute('aria-setsize'));
    expect(size).toBeGreaterThan(1);
    const horizontal = ['row-steps', 'sample-memory', 'slice-scores', 'case-changes'].includes(id);
    const [next, across] = horizontal ? ['ArrowDown', 'ArrowRight'] : ['ArrowRight', 'ArrowUp'];
    const place = async () => Number(await mark.getAttribute('aria-posinset'));

    const reached = new Set<number>();
    // Along one series to its end, then the next series from the start.
    for (let series = 0; series < size && reached.size < size; series += 1) {
      await page.keyboard.press('Home');
      for (let i = 0; i < series; i += 1) await page.keyboard.press(across);
      for (let before = 0, now = await place(); now !== before; ) {
        if (!reached.has(now)) {
          reached.add(now);
          const words = (await mark.textContent()) ?? '';
          expect(words).toMatch(/\d/);
          await expect(chart.locator('.nx-chart-ring')).toBeVisible();
          await page.keyboard.press('Enter');
          await expect(dialog.getByRole('heading', { level: 2 })).toHaveText(
            'The rows behind this mark',
          );
          await expect(dialog).toContainText(words);
          await expect(dialog.getByRole('grid')).toBeVisible();
          await page.keyboard.press('Escape');
          await expect(dialog).toHaveCount(0);
          await expect(plotOf(chart)).toBeFocused();
        }
        before = now;
        await page.keyboard.press(next);
        now = await place();
      }
    }
    expect([...reached].sort((a, b) => a - b)).toEqual(
      Array.from({ length: size }, (_, i) => i + 1),
    );
  });
}

test('the opened rows say where they come from', async ({ page }) => {
  await openCharts(page);
  const chart = chartIn(page, 'row-lengths');
  await plotOf(chart).focus();
  await page.keyboard.press('Enter');
  const dialog = page.locator('dialog[open]');
  await expect(dialog).toContainText('Sample claims, version 3');
  await expect(dialog).toContainText('Time range');
  await expect(dialog).toContainText('5,000 rows');
  await expect(dialog).toContainText('up to 128, Kept whole: 180');
  await expectAccessible(page);
});

test('a link beside the rows shows the page that it leads to', async ({ page }) => {
  await openCharts(page);
  await plotOf(chartIn(page, 'case-changes')).focus();
  await page.keyboard.press('Enter');
  const dialog = page.locator('dialog[open]');
  await dialog.getByRole('link', { name: /^All cases of/ }).press('Enter');
  await expect(page).toHaveURL(/#cases$/);
  await expect(dialog).toHaveCount(0);
});

test('a click opens the rows of the mark under the pointer', async ({ page }) => {
  await openCharts(page);
  const chart = chartIn(page, 'row-lengths');
  const plot = plotOf(chart);
  await plot.focus();
  for (let i = 0; i < 15; i += 1) await page.keyboard.press('ArrowRight');
  const ring = await chart.locator('.nx-chart-ring').boundingBox();
  if (!ring) throw new Error('The mark has no focus ring.');
  await page.mouse.move(ring.x - 200, ring.y - 100);
  // The bar is 40 rows high, so hardly to be seen. The pointer may be above it.
  await page.mouse.move(ring.x + ring.width / 2, ring.y - 10);
  await expect(chart.locator('.nx-chart-tip')).toContainText('up to 2,048');
  await page.mouse.click(ring.x + ring.width / 2, ring.y - 10);
  await expect(page.locator('dialog[open]')).toContainText('up to 2,048, Kept whole: 40');
});

test('the table shows the numbers of the chart', async ({ page }) => {
  await openCharts(page);
  const chart = chartIn(page, 'sample-loss');
  await chart.getByRole('button', { name: 'Show as table' }).click();
  const grid = chart.getByRole('grid');
  await expect(grid.getByRole('columnheader')).toContainText(['Step', 'Validation', 'Training']);
  await expect(grid.getByRole('row').filter({ hasText: '700' })).toContainText('0.88');
  await chart.getByRole('button', { name: 'Show as chart' }).click();
  await expect(plotOf(chart)).toBeVisible();
});

test.describe('exports', () => {
  async function exported(page: Page, item: string): Promise<{ name: string; content: Buffer }> {
    const chart = chartIn(page, 'slice-scores');
    await chart.getByRole('button', { name: 'Export' }).click();
    const waiting = page.waitForEvent('download');
    await page.getByRole('menuitem', { name: item }).click();
    const download = await waiting;
    return { name: download.suggestedFilename(), content: await readFile(await download.path()) };
  }

  test('a PNG file, twice as sharp', async ({ page }) => {
    await openCharts(page);
    const { name, content } = await exported(page, 'Picture (PNG)');
    expect(name).toMatch(/^slice-scores-\d{4}-\d\d-\d\d\.png$/);
    expect(content.subarray(1, 4).toString()).toBe('PNG');
    expect(content.readUInt32BE(16)).toBe(1920);
    expect(content.length).toBeGreaterThan(10_000);
    await expect(page.locator('[aria-live]').first()).toContainText('Saved slice-scores');
  });

  test('an SVG file and a CSV file with the same numbers', async ({ page }) => {
    await openCharts(page);
    const svg = (await exported(page, 'Picture that scales (SVG)')).content.toString();
    const csv = (await exported(page, 'Numbers (CSV)')).content.toString();
    for (const words of [
      'Is every category good enough for a release?',
      'Dataset version: Claims questions, version 3',
      'Sample size: 207 cases',
      'These numbers are made up',
    ]) {
      expect(svg).toContain(words);
      expect(csv).toContain(words);
    }
    const created = new RegExp(`Created:? ${new Date().getUTCFullYear()}-`);
    expect(svg).toMatch(created);
    expect(csv).toMatch(created);
    expect(csv).toContain('Appeals,0.725,');
  });
});

test('the export menu works with the keyboard and says why an item is blocked', async ({
  page,
}) => {
  await page.goto('/?only=buttons');
  const button = page.getByRole('button', { name: 'More actions' });
  await button.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menuitem', { name: 'Rename' })).toBeFocused();
  await page.keyboard.press('ArrowDown');
  const archive = page.getByRole('menuitem', { name: 'Archive' });
  await expect(archive).toBeFocused();
  await expect(archive).toHaveAccessibleDescription(
    'This model line is live. Stop its release first.',
  );
  await expectAccessible(page);
  await page.keyboard.press('Enter');
  await expect(page.getByText('Pressed 0 times')).toBeVisible();
  await page.keyboard.press('End');
  await page.keyboard.press('Enter');
  await expect(page.getByText('Pressed 1 times')).toBeVisible();
  await expect(button).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('menu')).toHaveCount(0);
  await expect(button).toBeFocused();
});

test('the colours follow when the theme changes while a chart is open', async ({ page }) => {
  await openCharts(page, 'chart-corners', '&theme=light');
  const chart = chartIn(page, 'corner-one');
  await plotOf(chart).focus();
  /** The colour in the middle of the only dot. */
  const dot = () =>
    chart.evaluate((element) => {
      const canvas = element.querySelector('canvas');
      const ring = element.querySelector('.nx-chart-ring');
      if (!canvas || !ring) return null;
      const area = canvas.getBoundingClientRect();
      const box = ring.getBoundingClientRect();
      const scale = canvas.width / area.width;
      const x = (box.x + box.width / 2 - area.x) * scale;
      const y = (box.y + box.height / 2 - area.y) * scale;
      const data = canvas.getContext('2d')?.getImageData(Math.round(x), Math.round(y), 1, 1).data;
      return `#${[...(data ?? [])]
        .slice(0, 3)
        .map((part) => part.toString(16).padStart(2, '0'))
        .join('')}`;
    });
  expect(await dot()).toBe(getPalette('light').series[0]);
  await page.getByLabel('Theme').selectOption('dark');
  await plotOf(chart).focus();
  await expect.poll(dot).toBe(getPalette('dark').series[0]);
});

test('the colours follow the theme of the computer', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await openCharts(page, 'chart-corners');
  const picture = () =>
    chartIn(page, 'corner-same').evaluate((element) =>
      element.querySelector('canvas')?.toDataURL(),
    );
  const light = await picture();
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect.poll(picture).not.toBe(light);
});

test('difficult data is said in the headline', async ({ page }) => {
  await openCharts(page, 'chart-corners');
  const headline = (id: string) => chartIn(page, id).getByRole('heading');
  await expect(headline('corner-none')).toHaveText('There is no data to show yet.');
  await expect(headline('corner-one')).toContainText('There is only one value so far.');
  await expect(headline('corner-same')).toContainText('All values are the same.');
  await expect(headline('corner-difference')).toHaveText('No clear difference, from 40 cases.');
  await expect(chartIn(page, 'corner-huge')).toContainText('Log axis');
  await expect(chartIn(page, 'corner-cut')).toContainText('The axis is cut.');
});

test('one million points stay usable', async ({ page }) => {
  await openCharts(page, 'chart-corners');
  const started = Date.now();
  await page.getByRole('button', { name: 'Draw one million points' }).click();
  const chart = chartIn(page, 'corner-million');
  await expect(chart.locator('canvas')).toBeVisible();
  await expect(chart).toContainText(/shows [\d,]+ of 1,000,000 marks/);
  const drawn = Date.now() - started;

  const plot = plotOf(chart);
  await plot.scrollIntoViewIfNeeded();
  const box = await plot.boundingBox();
  if (!box) throw new Error('The chart has no place on the screen.');
  await page.evaluate(() => {
    const frames: number[] = [];
    let last = performance.now();
    const tick = (now: number) => {
      frames.push(now - last);
      last = now;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
    Object.assign(window, { frames });
  });
  await page.mouse.move(box.x + 80, box.y + 100);
  await page.mouse.move(box.x + box.width - 80, box.y + 100, { steps: 60 });
  const frames = await page.evaluate(() => (window as unknown as { frames: number[] }).frames);
  frames.sort((a, b) => a - b);
  const slow = frames[Math.floor(frames.length * 0.95)] ?? 0;
  console.log(
    `one million points: drawn in ${drawn} ms, 95% of frames under ${slow.toFixed(1)} ms`,
  );
  expect(drawn).toBeLessThan(5000);
  expect(slow).toBeLessThan(100);

  // The spike that only one of the million points has is still there.
  await plot.focus();
  await page.keyboard.press('Home');
  await expect(markOf(chart)).toContainText('Day: 1');
  await expect(chart.getByRole('heading')).toContainText('The highest value is 60');

  // A screen reader gets the headline, one stop for the drawing, and the table. Not a million marks.
  const heard = (await chart.ariaSnapshot()).split('\n');
  expect(heard.length).toBeLessThan(60);
  expect(heard.join('\n')).toContain('The highest value is 60');
  await chart.getByRole('button', { name: 'Table' }).click();
  const table = chart.getByRole('grid');
  await expect(table).toHaveAttribute('aria-rowcount', /^\d+$/);
  expect(await table.getByRole('row').count()).toBeLessThan(60);
  const told = (await chart.ariaSnapshot()).split('\n');
  expect(told.length).toBeLessThan(400);
});

test('charts fit in a narrow window and at 200% zoom', async ({ page }) => {
  await page.setViewportSize({ width: 512, height: 700 });
  await openCharts(page);
  await expectNothingCutOff(page);
});

test.describe('several measures on one time axis', () => {
  const panel = (page: Page, id: string) => page.locator(`[data-panel="${id}"]`);
  const changes = (page: Page) => page.getByRole('list', { name: 'Changes in this time' });

  /** Where the ring around the mark of a day stands, from the edge of the window. */
  async function placeOf(page: Page, id: string, day: string): Promise<number> {
    const plot = panel(page, id).getByRole('listbox');
    await plot.focus();
    const mark = plot.getByRole('option');
    // Along the first version to its end, then the next one.
    for (const others of [0, 1]) {
      await page.keyboard.press('Home');
      for (let i = 0; i < others; i += 1) await page.keyboard.press('ArrowUp');
      for (let before = '', now = await mark.innerText(); now !== before; ) {
        if (now.includes(day)) break;
        await page.keyboard.press('ArrowRight');
        [before, now] = [now, await mark.innerText()];
      }
      if ((await mark.innerText()).includes(day)) break;
    }
    await expect(mark).toContainText(day);
    const box = await panel(page, id).locator('.nx-chart-ring').boundingBox();
    if (!box) throw new Error(`No ring in ${id}`);
    return box.x + box.width / 2;
  }

  test('a day is at the same place in every panel, at every zoom level', async ({ page }) => {
    await openCharts(page, 'timeline');
    for (let level = 0; level < 4; level += 1) {
      const [quality, savings] = [
        await placeOf(page, 'quality', 'Nov 10, 2026'),
        await placeOf(page, 'savings', 'Nov 10, 2026'),
      ];
      expect(Math.abs(quality - savings), `level ${level}`).toBeLessThanOrEqual(1);
      await page.getByRole('button', { name: 'Zoom in' }).click();
    }
  });

  test('a change opens with the keyboard, and gives the focus back', async ({ page }) => {
    await openCharts(page, 'timeline');
    const mark = changes(page).getByRole('button', { name: /v3 replaced v2/ });
    await mark.focus();
    await page.keyboard.press('Enter');
    const dialog = page.locator('dialog[open]');
    await expect(dialog).toContainText('v3 replaced v2');
    await expect(dialog).toContainText('Routing policy 2 replaced 1');
    await page.keyboard.press('Escape');
    await expect(mark).toBeFocused();
  });

  test('dragging zooms in and opens nothing', async ({ page }) => {
    await openCharts(page, 'timeline');
    const box = await panel(page, 'savings').locator('canvas').boundingBox();
    if (!box) throw new Error('No plot');
    const y = box.y + box.height / 2;
    await page.mouse.move(box.x + box.width * 0.5, y);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.6, y, { steps: 4 });
    await page.mouse.move(box.x + box.width * 0.75, y, { steps: 4 });
    await page.mouse.up();
    await expect(page.getByRole('group', { name: 'Stretch of time' })).not.toContainText('90 days');
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await page.getByRole('button', { name: 'Show all' }).click();
    await expect(page.getByRole('group', { name: 'Stretch of time' })).toContainText('90 days');
  });
});
