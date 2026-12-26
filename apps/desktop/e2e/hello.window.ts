import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { _electron, expect, test } from '@playwright/test';

// With data of its own, no other copy of the app can answer in its place.
let data: string;
test.beforeEach(() => {
  data = mkdtempSync(path.join(tmpdir(), 'nx hello '));
});
test.afterEach(() => rmSync(data, { recursive: true, force: true, maxRetries: 10 }));

test('the desktop window opens and shows the hello screen', async () => {
  const folder = fileURLToPath(new URL('..', import.meta.url));
  const app = await test.step('the app starts', () =>
    _electron.launch({ args: [folder, `--data-dir=${data}`] }));
  const window = await test.step('its window opens', () => app.firstWindow());
  await window.getByRole('link', { name: 'Hello' }).click();
  await expect(window.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await window.getByLabel('Name').fill('Ada');
  await window.keyboard.press('Enter');
  await expect(window.getByRole('list', { name: 'Greetings' })).toContainText('Hello, Ada.');
  expect(await window.evaluate(() => typeof (globalThis as { require?: unknown }).require)).toBe(
    'undefined',
  );
  await test.step('the app closes', () => app.close());
});
