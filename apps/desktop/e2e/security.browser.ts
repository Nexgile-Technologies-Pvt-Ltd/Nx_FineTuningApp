import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/** The admin console on the real engine: each part, and an action from the click to its log entry. */

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

test('the console shows each part, and checks the activity log', async ({ page }) => {
  await page.goto('/#/security/console');
  const parts = page.getByRole('grid', { name: 'Parts of the app' });
  const works = parts.getByRole('row', { name: /^Database/ }).getByText('Works');
  await expect(works).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('tab', { name: 'Sign-in' })).toHaveCount(0);
  await expectAccessible(page);

  await page.getByRole('button', { name: 'Check the whole activity log' }).click();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'Start' }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const done = page.getByRole('grid', { name: 'What admins did here last' });
  await expect(done.getByRole('row', { name: /Check the whole activity log Done/ })).toBeVisible({
    timeout: 30_000,
  });
});
