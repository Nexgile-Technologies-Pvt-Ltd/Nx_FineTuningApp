import { expect, test } from '@playwright/test';

test('the hello screen saves a greeting', async ({ page }) => {
  await page.goto('/#/hello');
  await expect(page.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await page.getByLabel('Name').fill('Zoë');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Zoë.');
  await page.reload();
  await expect(page.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Zoë.');
});
