import { readFileSync } from 'node:fs';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/** What finance gets, on the real engine: the codes, the rule that counts model lines, the files, and the
 * net savings. */

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

test('codes, the counting rule and the files of a month', async ({ page }) => {
  await page.goto('/#/cost?view=months');
  await expect(page.getByRole('grid', { name: 'Months' })).toBeVisible();
  await expectAccessible(page);

  await page.getByRole('button', { name: 'Change your codes' }).click();
  await page.getByLabel(/^Answering requests/).fill('610000');
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Save the codes' }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);

  await page.getByRole('button', { name: 'Change the rule' }).click();
  await page.getByLabel('At least').fill('5');
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Save the rule' }).click();
  await expect(page.getByText(/was live on at least 5 days of the month/)).toBeVisible();

  // the keyboard is enough to open a month
  await page.getByRole('grid', { name: 'Months' }).getByRole('row').nth(1).press('Enter');
  await expect(page.getByRole('button', { name: /^Close / })).toBeVisible();
  await expect(page.getByText(/is not over yet/)).toBeVisible();
  await expectAccessible(page);

  const month = /months\/(\d{4}-\d\d)/.exec(page.url())?.[1] ?? '';
  for (const [button, file] of [
    ['Save the costs (CSV)', 'costs'],
    ['Save what counts (CSV)', 'lines'],
  ] as const) {
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: button }).click(),
    ]);
    expect(download.suggestedFilename()).toContain(`${month} not closed.csv`);
    const answer = await page.request.get(`/api/v1/cost/months/${month}/${file}.csv`);
    // the same bytes as the engine sent
    expect(readFileSync(await download.path()).equals(await answer.body())).toBe(true);
  }
});

test('net savings of a month: the empty state, and how training is spread', async ({ page }) => {
  await page.goto('/#/cost?view=savings');
  await expect(page.getByText(/^No savings in /)).toBeVisible();
  await expectAccessible(page);

  await page.getByRole('button', { name: 'Change how training is spread' }).press('Enter');
  await expectAccessible(page);
  const months = page.getByLabel(/^Months/);
  await expect(months).toHaveValue('12');
  await months.fill('24');
  await months.press('Enter');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByText(/Each cost is spread over 24 months/)).toBeVisible();
  const saved = await page.request.get('/api/v1/cost/spread');
  expect(await saved.json()).toEqual({ months: 24 });
});
