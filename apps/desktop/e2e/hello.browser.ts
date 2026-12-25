import { expect, test } from '@playwright/test';

test('the hello screen saves a greeting', async ({ page }) => {
  await page.goto('/#/hello');
  await expect(page.getByRole('heading', { name: 'Hello' })).toBeVisible();
  // The window test shares this workspace, so the list may be empty or not.
  await expect(page.getByText('Loading greetings')).toBeHidden();
  await page.getByLabel('Name').fill('Zoë');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Zoë.');
  await page.reload();
  await expect(page.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Zoë.');
});
