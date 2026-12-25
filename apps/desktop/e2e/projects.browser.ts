import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/**
 * The way of a user through projects and model lines, on the real engine. All names are made up.
 * Each run makes projects of its own, because the tests of one run share the workspace.
 */

const LONG = `Sample: ${'Bearbeitung von Schadensmeldungen '.repeat(5)}`.trim();
const RIGHT_TO_LEFT = 'Sample: فرز المطالبات 🧾';

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const projects = status.modules.find((it: { name: string }) => it.name === 'projects');
  test.skip(projects?.source !== 'real', 'The module `projects` is switched off.');
});

const unique = (name: string) => `Sample: ${name} ${Date.now()}${Math.floor(Math.random() * 1000)}`;

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

async function createProject(page: Page, name: string): Promise<void> {
  await page.goto('/#/projects/all');
  await page.getByRole('button', { name: 'Create a project' }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Create a project' });
  await dialog.getByLabel('Name', { exact: true }).fill(name);
  await dialog.getByLabel('Business unit').fill('Sample: Insurance');
  await dialog.getByLabel('Owner').fill('Dana (made up)');
  await dialog.getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
}

async function fillLine(page: Page, name: string): Promise<void> {
  await page.getByRole('button', { name: 'Add a model line' }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Add a model line' });
  await dialog.getByLabel('Name', { exact: true }).fill(name);
  await dialog.getByLabel('Task').fill('Sort claims by urgency.');
  await dialog.getByRole('button', { name: 'Create model line' }).click();
}

const heading = (page: Page, name: string) => page.getByRole('heading', { level: 1, name });
const openProject = (page: Page) =>
  page.getByRole('combobox', { name: 'Project', exact: true }).locator('option:checked');
const lines = (page: Page) => page.getByRole('link', { name: 'Model lines' }).last();

test('a project and its model lines from the first step to deletion', async ({ page }) => {
  const project = unique('Claims');
  await createProject(page, project);
  await expect(page.getByRole('heading', { name: 'No model lines yet' })).toBeVisible();
  await expect(openProject(page)).toHaveText(project);
  await expectAccessible(page);

  await fillLine(page, 'Claims triage');
  await expect(heading(page, 'Claims triage')).toBeVisible();
  const main = page.getByRole('main');
  for (const part of ['Data', 'Runs', 'Versions', 'Tests', 'Policy', 'Endpoint']) {
    await expect(main.getByRole('heading', { level: 2, name: part, exact: true })).toBeVisible();
  }
  // Each part leads to its own screen, for this line only.
  const id = page.url().match(/lines\/([^?]+)/)?.[1];
  await main.getByRole('link', { name: 'Open the datasets' }).click();
  await expect(page).toHaveURL(new RegExp(`/datasets\\?project=.+&line=${id}$`));
  await page.goBack();
  await expectAccessible(page);

  // The same name again is refused, and the form offers another one.
  await lines(page).click();
  await fillLine(page, ' claims  TRIAGE');
  const dialog = page.getByRole('dialog', { name: 'Add a model line' });
  await expect(dialog).toContainText('claims TRIAGE 2');
  await expect(dialog.getByLabel('Name', { exact: true })).toBeFocused();
  await expectAccessible(page);
  await dialog.getByLabel('Name', { exact: true }).fill('Claims triage 2');
  await dialog.getByRole('button', { name: 'Create model line' }).click();
  await expect(heading(page, 'Claims triage 2')).toBeVisible();

  // Archived: read-only, and out of the list.
  await page.getByRole('button', { name: 'Model line', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Archive' }).click();
  await page.getByRole('button', { name: 'Archive model line' }).click();
  await expect(page.getByText('This model line is archived')).toBeVisible();
  await page.getByRole('button', { name: 'Model line', exact: true }).click();
  await expect(page.getByRole('menuitem', { name: 'Change' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  await page.keyboard.press('Escape');
  await lines(page).click();
  const table = page.getByRole('grid', { name: 'Model lines' });
  await expect(table.getByText('Claims triage', { exact: true })).toBeVisible();
  await expect(table.getByText('Claims triage 2')).toHaveCount(0);
  await page.getByLabel('Show archived ones too').check();
  await table.getByText('Claims triage 2').click();
  await page.getByRole('button', { name: 'Restore model line' }).click();
  await expect(page.getByText('This model line is archived')).toHaveCount(0);

  // Deleting needs the exact name.
  await page.getByRole('button', { name: 'Model line', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Delete' }).click();
  const question = page.getByRole('alertdialog');
  await expect(question).toContainText('This cannot be undone');
  await expectAccessible(page);
  await question.getByLabel('Type “Claims triage 2” to confirm').fill('Claims triage');
  await expect(question.getByRole('button', { name: 'Delete model line' })).toHaveAttribute(
    'aria-disabled',
    'true',
  );
  await question.getByLabel('Type “Claims triage 2” to confirm').fill('Claims triage 2');
  await question.getByRole('button', { name: 'Delete model line' }).click();
  await expect(heading(page, project)).toBeVisible();
  await expect(table.getByText('Claims triage', { exact: true })).toBeVisible();
  await expect(table.getByText('Claims triage 2')).toHaveCount(0);
});

test('two projects never show the lines of each other', async ({ page }) => {
  const [claims, service] = [unique('Claims'), unique('Service')];
  await createProject(page, claims);
  await fillLine(page, 'Triage of claims');
  await expect(heading(page, 'Triage of claims')).toBeVisible();
  const claimsLine = page.url();
  await createProject(page, service);
  // The same name is allowed in another project.
  await fillLine(page, 'Triage of claims');
  await expect(heading(page, 'Triage of claims')).toBeVisible();
  expect(page.url()).not.toBe(claimsLine);
  await lines(page).click();
  await fillLine(page, 'Only in service');
  await expect(heading(page, 'Only in service')).toBeVisible();

  const box = page.getByRole('combobox', { name: 'Search this project' });
  await box.fill('only in');
  await expect(page.getByRole('option', { name: /Only in service/ })).toBeVisible();
  await page.keyboard.press('Escape');

  await page.getByRole('combobox', { name: 'Project', exact: true }).selectOption(claims);
  await expect(heading(page, claims)).toBeVisible();
  const table = page.getByRole('grid', { name: 'Model lines' });
  await expect(table.getByText('Triage of claims')).toHaveCount(1);
  await expect(table.getByText('Only in service')).toHaveCount(0);
  await box.fill('only in');
  await expect(page.getByText('Nothing found')).toBeVisible();
  await expect(page.getByRole('option', { name: /Only in service/ })).toHaveCount(0);

  // A link to a line opens the project it belongs to, also without the project in the address.
  await page.getByRole('combobox', { name: 'Project', exact: true }).selectOption(service);
  await expect(heading(page, service)).toBeVisible();
  await page.goto(claimsLine.replace(/\?.*/, ''));
  await expect(heading(page, 'Triage of claims')).toBeVisible();
  await expect(openProject(page)).toHaveText(claims);
  expect(page.url()).toBe(claimsLine);
});

test('long, right-to-left and emoji names are kept and shown whole', async ({ page }) => {
  await createProject(page, unique('Names 🗂️'));
  for (const name of [LONG, RIGHT_TO_LEFT]) {
    await fillLine(page, name);
    await expect(heading(page, name)).toBeVisible();
    const wide = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(wide).toBeLessThanOrEqual(0);
    await lines(page).click();
  }
  const table = page.getByRole('grid', { name: 'Model lines' });
  await expect(table.getByText(RIGHT_TO_LEFT)).toBeVisible();
  await expect(table.getByText(LONG)).toBeVisible();
});

test('a project is changed, archived, restored and deleted', async ({ page }) => {
  const name = unique('Budget');
  await createProject(page, name);
  await fillLine(page, 'First line');
  await lines(page).click();
  await page.getByRole('button', { name: 'Project', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Change' }).click();
  const form = page.getByRole('dialog', { name: 'Change the project' });
  await form.getByLabel('Name', { exact: true }).fill(`${name} new`);
  await form.getByLabel('Budget').fill('1,250.50');
  await form.getByRole('button', { name: 'Save changes' }).click();
  await expect(heading(page, `${name} new`)).toBeVisible();
  await expect(page.getByText('$1,250.50')).toBeVisible();
  await expect(openProject(page)).toHaveText(`${name} new`);

  await page.getByRole('button', { name: 'Project', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Archive' }).click();
  await page.getByRole('button', { name: 'Archive project' }).click();
  await expect(page.getByText('This project is archived')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add a model line' })).toHaveCount(0);
  await page.getByRole('grid').getByText('First line').click();
  await expect(page.getByText('Restore the project to change something')).toBeVisible();
  await page.getByRole('link', { name: 'Open the project' }).click();
  await page.getByRole('button', { name: 'Restore project' }).click();
  await expect(page.getByText('This project is archived')).toHaveCount(0);

  await page.getByRole('button', { name: 'Project', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Delete' }).click();
  const question = page.getByRole('alertdialog');
  await expect(question).toContainText('model lines: 1');
  await question.getByLabel(/^Type/).fill(`${name} new`);
  await question.getByRole('button', { name: 'Delete project' }).click();
  await expect(heading(page, 'All projects')).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Projects' }).getByText(name)).toHaveCount(0);
});
