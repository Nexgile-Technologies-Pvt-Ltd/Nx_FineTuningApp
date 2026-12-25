import { fileURLToPath } from 'node:url';
import { _electron, expect, test } from '@playwright/test';

test('the desktop window opens and shows the hello screen', async () => {
  const app = await _electron.launch({ args: [fileURLToPath(new URL('..', import.meta.url))] });
  const window = await app.firstWindow();
  await window.getByRole('link', { name: 'Hello' }).click();
  await expect(window.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await window.getByLabel('Name').fill('Ada');
  await window.keyboard.press('Enter');
  await expect(window.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Ada.');
  expect(await window.evaluate(() => typeof (globalThis as { require?: unknown }).require)).toBe(
    'undefined',
  );
  await app.close();
});
