import { expect, test } from '@playwright/test';

test('a rule hides a model from the catalogue, with the keyboard only', async ({ page }) => {
  await page.goto('/#/catalogue');
  await expect(page.getByText('Granite 4.2 30B')).toBeVisible();
  await expect(page.getByText('made on')).toBeVisible();
  await page.getByRole('button', { name: 'Rules for models' }).press('Enter');
  await page.getByRole('button', { name: 'Add rule' }).press('Enter');
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('By', { exact: true }).selectOption('publisher');
  await dialog.getByLabel('Publisher').selectOption('IBM');
  await dialog.getByLabel('Reason').fill('Only for this test.');
  await page.keyboard.press('Enter');
  await expect(page.getByText('The rule was changed')).toBeVisible();
  await page.goto('/#/catalogue');
  await expect(page.getByText('Gemma 4 E2B')).toBeVisible();
  await expect(page.getByText('Granite 4.2 30B')).toBeHidden();
});

test('the page of a hosted model names the terms that lock it as a teacher', async ({ page }) => {
  await page.goto('/#/catalogue/models/claude-opus-5-6');
  const teacher = page.getByRole('group', { name: 'Teacher: not allowed' });
  await expect(teacher).toContainText('Section D.4');
  await expect(teacher.getByRole('link')).toHaveAttribute('href', /anthropic\.com/);
  await expect(page.getByText('It is not legal advice')).toBeVisible();
});

test('a connection to a model service stays off until its address is allowed', async ({ page }) => {
  await page.goto('/#/catalogue');
  await page.getByRole('button', { name: 'Connections' }).press('Enter');
  await expect(page.getByText('No connections yet')).toBeVisible();
  await page.getByRole('button', { name: 'Add connection' }).first().press('Enter');
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Name', { exact: true }).fill('Sample connection');
  await dialog.getByLabel('Key', { exact: true }).fill('sample-key-0001');
  await dialog.getByLabel('Keep the key only until the app closes').press('Space');
  await page.keyboard.press('Enter');
  await expect(page.getByText('Address not allowed yet')).toBeVisible();
  await expect(page.getByText('sample-key-0001')).toHaveCount(0);
});
