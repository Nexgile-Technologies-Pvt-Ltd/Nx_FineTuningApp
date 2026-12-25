import { readFileSync } from 'node:fs';
import { expect, type Locator, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * The view "Over time" of a model line. The project and the line are real. What happened to the
 * line is played, from the made-up story in fixtures/timeline: v3 replaced v2 on 6 November, and
 * the quality fell.
 */
const STORY = JSON.parse(
  readFileSync(new URL('../../../fixtures/timeline/line.json', import.meta.url), 'utf8'),
).timeline;

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const projects = status.modules.find((it: { name: string }) => it.name === 'projects');
  test.skip(projects?.source !== 'real', 'The module `projects` is switched off.');
});

/** The address of the view for a new line. */
async function newLine(page: Page): Promise<string> {
  const post = async (path: string, data: object) =>
    (await page.request.post(`/api/v1/${path}`, { data })).json();
  const owner_name = 'Dana (made up)';
  const project = await post('projects', {
    name: `Sample: Over time ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Insurance',
    owner_name,
  });
  const line = await post(`projects/${project.id}/lines`, {
    name: 'Claims triage',
    task_description: 'Sort claims by urgency.',
    owner_name,
  });
  return `/#/projects/lines/${line.id}?project=${project.id}&view=time`;
}

async function open(page: Page): Promise<string> {
  await page.route('**/api/v1/projects/lines/*/timeline?*', (route) =>
    route.fulfill({ json: STORY }),
  );
  const address = await newLine(page);
  await page.goto(address);
  await expect(page.locator('.nx-timeline canvas').last()).toBeVisible();
  return address;
}

const PANELS = ['quality', 'drift', 'traffic', 'savings'];
const panel = (page: Page, id: string) => page.locator(`[data-panel="${id}"]`);
const timeWindow = (page: Page) => page.getByRole('group', { name: 'Stretch of time' });
const press = async (button: Locator) => {
  await button.focus();
  await button.press('Enter');
};

test('a drop leads to its change, and to the days before and after, with the keyboard', async ({
  page,
}) => {
  await open(page);
  await expect(page.locator('[data-chart="line-over-time"]')).toContainText(
    'The quality fell from 88.6% to 70.8% after “v3 replaced v2” on Nov 6, 2026',
  );
  // Two changes within three minutes stand under one mark, and both can be opened.
  await press(page.getByRole('button', { name: /^2 changes, Nov 6, 2026/ }));
  const dialog = page.locator('dialog[open]');
  await expect(dialog.getByRole('link', { name: 'Open v3' })).toBeVisible();
  await expect(dialog.getByRole('link', { name: 'Open the routing policy' })).toBeVisible();
  await press(dialog.getByRole('button', { name: 'Compare before and after' }).first());
  await expect(dialog).toHaveCount(0);
  await expect(page).toHaveURL(/a=2026-10-20_2026-11-05&b=2026-11-07_2026-11-23/);
  await expect(page.getByRole('grid', { name: 'Period B against period A' })).toContainText(
    'B is worse',
  );
});

test('the panels stay on one time axis, however far one zooms in', async ({ page }) => {
  await open(page);
  const across = async (id: string) => {
    const box = await panel(page, id).locator('canvas').boundingBox();
    if (!box) throw new Error(`No plot in ${id}`);
    return [Math.round(box.x), Math.round(box.width)];
  };
  /** Where the line below the pointer stands, for the middle of a panel. */
  const cross = page.locator('.nx-timeline-cross');
  for (const days of [90, 45, 23, 12]) {
    await expect(timeWindow(page)).toContainText(`${days} days`);
    const edges = await Promise.all(PANELS.map(across));
    expect(new Set(edges.map(String)).size, `${days} days`).toBe(1);
    const [, width = 0] = edges[0] ?? [];
    const places: number[] = [];
    for (const id of ['traffic', 'savings']) {
      await panel(page, id)
        .locator('canvas')
        .hover({ position: { x: width * 0.62, y: 60 } });
      await expect(cross).toBeVisible();
      places.push((await cross.boundingBox())?.x ?? 0);
    }
    expect(Math.abs((places[0] ?? 0) - (places[1] ?? 9)), `${days} days`).toBeLessThanOrEqual(1);
    await page.getByRole('button', { name: 'Zoom in' }).click();
  }
});

test('the same as tables, and as one picture', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Export' }).click();
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('menuitem', { name: 'Picture that scales (SVG)' }).click(),
  ]);
  const picture = readFileSync(await file.path(), 'utf8');
  for (const words of ['Quality.', 'Drift.', 'Share of traffic.', 'Net savings.', 'v3 replaced v2'])
    expect(picture).toContain(words);
  expect(picture).toContain('Sample data. These numbers are made up.');
  await page.getByRole('button', { name: 'Show as table' }).click();
  for (const name of ['Quality', 'Drift', 'Share of traffic', 'Net savings']) {
    await expect(page.getByRole('grid', { name: `${name} as a table` })).toBeVisible();
  }
});

test('a line without live traffic says why each panel is empty', async ({ page }) => {
  await page.goto(await newLine(page));
  await expect(page.locator('[data-chart="line-over-time"]')).toContainText('There is no data');
  for (const id of PANELS) {
    const empty = panel(page, id).locator('.nx-timeline-nothing');
    await expect(empty).toHaveText(/\S.+\./);
  }
});

test('meets WCAG 2.2 AA in both themes, with the keyboard and at 320 pixels', async ({ page }) => {
  const address = await open(page);
  expect(await checkScreen(page, address)).toEqual([]);
});
