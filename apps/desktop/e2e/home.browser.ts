import { readFileSync } from 'node:fs';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/**
 * The home screen with the real engine. Until the router is switched on, its stand-in delivers
 * invented requests, and the screen says so. So this test compares figures with each other and
 * not with fixed amounts.
 */

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const projects = status.modules.find((it: { name: string }) => it.name === 'projects');
  test.skip(projects?.source !== 'real', 'The module `projects` is switched off.');
  await request.put('/api/v1/projects/home/settings', {
    data: { baseline: null, currency: null, rates: [] },
  });
});

/** A router without traffic has no figures to compare. The stand-in always has some. */
async function needTraffic(page: Page): Promise<void> {
  const answer = await page.request.get('/api/v1/projects/home/value');
  const { total } = await answer.json();
  test.skip(total.requests === 0, 'No request has gone through the router of this engine.');
}

const figure = (page: Page, name: string) =>
  page.getByRole('button', { name: new RegExp(`^${name}`) });

const OTHERS = ['Tokens processed', 'Inference cost', 'On tuned models'];

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

test('another baseline changes the savings and nothing else, with the keyboard', async ({
  page,
}) => {
  await needTraffic(page);
  await page.goto('/#/?all=1');
  await expect(page.getByRole('heading', { level: 1, name: 'Home' })).toBeVisible();
  await expect(figure(page, 'Savings')).toContainText('no data');
  await expectAccessible(page);
  const before = await Promise.all(OTHERS.map((name) => figure(page, name).textContent()));

  await page.getByRole('button', { name: 'Choose a baseline' }).press('Enter');
  const dialog = page.getByRole('dialog', { name: 'What do you compare with?' });
  await dialog.getByRole('searchbox').fill('opus');
  const models = dialog.getByRole('grid', { name: 'Models with a price' });
  await expect(models.getByRole('row')).toHaveCount(2);
  await expectAccessible(page);
  await models.getByRole('row').nth(1).focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeHidden();

  await expect(figure(page, 'Savings|Loss')).not.toContainText('no data');
  await expect(page.getByText(/Way of buying:/)).toBeVisible();
  const after = await Promise.all(OTHERS.map((name) => figure(page, name).textContent()));
  expect(after).toEqual(before);
  await expectAccessible(page);

  await figure(page, 'Inference cost').press('Enter');
  const rows = page.getByRole('dialog', { name: 'Inference cost' });
  await expect(rows.getByRole('grid')).toBeVisible();
  await expectAccessible(page);
  await page.keyboard.press('Escape');
  await expect(rows).toBeHidden();
  await expect(figure(page, 'Inference cost')).toBeFocused();
});

test('the file has the numbers of the screen, the period and the time zone', async ({ page }) => {
  await needTraffic(page);
  await page.goto('/#/?all=1&period=quarter');
  const requests = /([\d,]+) requests/.exec(
    (await figure(page, 'Tokens processed').textContent()) ?? '',
  )?.[1];
  const waiting = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export' }).first().click();
  await page.getByRole('menuitem', { name: 'All rows as a table (CSV)' }).click();
  const file = await waiting;
  expect(file.suggestedFilename()).toMatch(/^quarter-\d{4}-\d\d-01\.csv$/);
  const [head = '', ...lines] = readFileSync(await file.path(), 'utf8')
    .trim()
    .split(/\r?\n/);
  const at = (name: string) => head.replace('\uFEFF', '').split(',').indexOf(name);
  const total = lines.filter((line) => line.startsWith('total')).map((line) => line.split(','));
  expect(total[0]?.[at('requests')]).toBe(requests?.replace(',', ''));
  const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  expect(total[0]?.[at('time_zone')]).toBe(zone);
  expect(total[0]?.[at('period_from')]).toMatch(/^\d{4}-(01|04|07|10)-01$/);
});

test('a period without requests says "no data"', async ({ page }) => {
  await page.goto('/#/?all=1&day=2020-05-01');
  for (const name of [...OTHERS, 'Savings']) {
    await expect(figure(page, name)).toContainText('no data');
  }
  await expect(page.getByText('No data in this period')).toBeVisible();
  await page.setViewportSize({ width: 400, height: 900 });
  await expectAccessible(page);
  const wide = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(wide).toBeLessThanOrEqual(400);
});
