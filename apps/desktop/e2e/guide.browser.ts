/**
 * The guide of a new model line (WS-6), from an empty workspace to the last step of the practice
 * line. The test does only what the guide says, on the real screens and with the practice files.
 *
 * It shows that the way works. Whether a person finds it without help is another question, and only
 * people can answer it.
 */
import { expect, type Page, test } from '@playwright/test';
import { type PathApp, startPathApp } from './path-app';
import { checkScreen } from './wcag';

let app: PathApp;

test.beforeAll(async () => {
  app = await startPathApp();
});

test.afterAll(() => app?.stop());

test('the practice line, step by step as the guide says', async ({ page, context }) => {
  test.setTimeout(120_000);
  page.setDefaultTimeout(20_000);
  const guide = page.getByRole('region', { name: 'Guide', exact: true });
  const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
  const button = (name: string | RegExp) => page.getByRole('button', { name }).first();
  const isAt = (number: number, title: string) =>
    expect(guide).toContainText(`Step ${number} of 10: ${title}`, { timeout: 30_000 });
  await page.goto(app.url);

  await test.step('an empty workspace leads to the practice project', async () => {
    await expect(page.getByText('New here?')).toBeVisible();
    await button('Practise on made-up data').click();
    await expect(page.locator('main h1')).toHaveText('Guide: Sort expense claims');
    await expect(page.getByText(/practice project/).first()).toBeVisible();
    await button('Start the guide').click();
    await expect(page.locator('main h1')).toHaveText('Fit check');
    await isAt(2, 'Fit check');
  });

  await test.step('the fit check says "not yet", and is overruled for practice', async () => {
    await page.getByRole('radio', { name: 'One kind of work' }).check();
    await button('Decide').click();
    // "Not yet" does not stop the guide. The work on the examples goes on.
    await isAt(5, 'Build dataset');
    await button('Overrule this').click();
    await dialog.getByLabel('Who answers for this').fill('Dana Sample');
    await dialog.getByLabel('Main reason').selectOption({ label: 'Another reason' });
    await dialog.getByLabel('Why it is worth it').fill('Practice');
    await dialog.getByRole('button', { name: /^Overrule/ }).click();
    await expect(dialog).toHaveCount(0);
  });

  await test.step('a dataset from the practice file', async () => {
    const file = await save(page, 'Save the practice file');
    await guide.getByRole('button', { name: 'Open the datasets' }).click();
    await button('New dataset').click();
    await dialog.getByLabel('Name', { exact: true }).fill('Practice claims');
    await dialog.getByRole('button', { name: 'Create dataset' }).click();
    await page.getByRole('tab', { name: 'Import and export' }).click();
    const chooser = page.waitForEvent('filechooser');
    await button('Choose files').click();
    await (await chooser).setFiles(file);
    await page.getByRole('radio', { name: 'People' }).check();
    await page.getByLabel(/What allows you/).fill('Made up for practice');
    await button('Import the file').click();
    await expect(page.getByRole('list', { name: 'Imported files' })).toContainText('Done');
  });

  await test.step('left in the middle, and continued in a new window', async () => {
    await guide.getByRole('button', { name: 'Leave the guide' }).click();
    await expect(guide).toHaveCount(0);
    await page.close();
    page = await context.newPage();
  });
  await finish(page);
});

/** Saves a practice file from the guide, under the name that the app gives it. */
async function save(page: Page, label: string): Promise<string> {
  const started = page.waitForEvent('download');
  await page.getByRole('button', { name: label }).click();
  const download = await started;
  const path = test.info().outputPath(download.suggestedFilename());
  await download.saveAs(path);
  return path;
}

/** The second half, in the new window. */
async function finish(page: Page) {
  page.setDefaultTimeout(20_000);
  const guide = page.getByRole('region', { name: 'Guide', exact: true });
  const dialog = page.getByRole('dialog').or(page.getByRole('alertdialog'));
  const button = (name: string | RegExp) => page.getByRole('button', { name }).first();
  const isAt = (number: number, title: string) =>
    expect(guide).toContainText(`Step ${number} of 10: ${title}`, { timeout: 30_000 });

  await test.step('the rows are still there', async () => {
    await page.goto(`${app.url}#/projects`);
    await page.getByRole('row', { name: /Sort expense claims/ }).dblclick();
    await expect(page.locator('main h1')).toHaveText('Sort expense claims');
    await button('Guide').click();
    await button('Go on').click();
    await isAt(5, 'Build dataset');
    await expect(page.locator('main h1')).toContainText('Practice claims, version 1');
    await page.getByRole('tab', { name: 'Split and overlap' }).click();
    await button('Split rows').click();
    await button('Check again').click();
    await expect(page.getByText('No open overlap')).toBeVisible({ timeout: 20_000 });
    await button('Freeze version').click();
    await dialog.getByRole('button', { name: 'Freeze version' }).click();
    await isAt(6, 'Train');
  });

  await test.step('a decision, and the training', async () => {
    await guide.getByRole('button', { name: 'Open the training' }).click();
    await button('New training').click();
    await expect(page.getByText(/This step needs a decision first/)).toBeVisible();
    await page.getByRole('link', { name: 'Decisions', exact: true }).click();
    await page.getByRole('row', { name: /Practice claims/ }).dblclick();
    await page.getByRole('radio', { name: 'Approve' }).check();
    await page.getByLabel('Reason').fill('I have read 20 of the made-up rows.');
    await button('Save the decision').click();
    await expect(page.getByText(/Approved/).first()).toBeVisible();
    await guide.getByRole('button', { name: 'Open the training' }).click();
    await button('New training').click();
    await button('Show the plan').click();
    await button(/^Start \d+ runs?$/).click();
    await isAt(7, 'Evaluate');
  });

  await test.step('a test from the practice file', async () => {
    const file = await save(page, 'Save the practice test');
    await guide.getByRole('button', { name: 'Open the tests' }).click();
    await button('New test set').click();
    await dialog.getByLabel('Name', { exact: true }).fill('Practice test');
    const chooser = page.waitForEvent('filechooser');
    await dialog.getByRole('button', { name: 'Choose files' }).click();
    await (await chooser).setFiles(file);
    await dialog.getByRole('button', { name: 'Create test set' }).click();
    await button('Start a run').click();
    await expect(dialog.getByLabel('Version', { exact: true })).toContainText('v1');
    await dialog.getByRole('button', { name: 'Start the run' }).click();
    // Every answer is right, and still it may not be released: nobody has compared it.
    await expect(page.getByText('144 of 144 passed')).toBeVisible({ timeout: 30_000 });
    await expect(guide).toContainText('Needs attention');
  });

  await test.step('a practice version needs no release, so the last steps can be skipped', async () => {
    for (const [number, title] of [
      [7, 'Evaluate'],
      [8, 'Approve'],
      [9, 'Serve'],
      [10, 'Monitor'],
    ] as const) {
      await isAt(number, title);
      await guide.getByRole('button', { name: 'Skip this step' }).click();
    }
    await expect(guide).toContainText('Every step of the guide is done');
  });

  await test.step('a screen below the guide, and its own page, meet the rules', async () => {
    expect(await checkScreen(page, `${app.url}#/projects`)).toEqual([]);
    await expect(guide).toBeVisible();
    await guide.getByRole('link', { name: 'All steps' }).click();
    await expect(page.getByRole('list', { name: 'Steps of the guide' })).toBeVisible();
    await expect(page.getByText('You have seen the whole way', { exact: true })).toBeVisible();
    expect(await checkScreen(page, page.url())).toEqual([]);
  });
}
