import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/** The frame around the screens. It needs only modules that are switched on. */

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

const menu = (page: Page) => page.getByRole('navigation', { name: 'Main' });

for (const colorScheme of ['light', 'dark'] as const) {
  test(`the frame passes the accessibility checks, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await page.goto('/#/settings');
    await expect(page.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
    await expectAccessible(page);
    await page.getByRole('combobox', { name: 'Search this project' }).fill('e');
    await expect(page.getByRole('listbox').getByRole('option').first()).toBeVisible();
    await expectAccessible(page);
  });
}

test('the frame works with the keyboard alone', async ({ page }) => {
  await page.goto('/#/settings');
  await expect(page.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', { name: 'Skip to the content' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();

  await page.keyboard.press('ControlOrMeta+k');
  const box = page.getByRole('combobox', { name: 'Search this project' });
  await expect(box).toBeFocused();
  await page.keyboard.type('hell');
  await expect(page.getByRole('option', { name: 'Hello', selected: true })).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/#\/hello$/);
  await expect(page).toHaveTitle('Hello - Nx FineTuningApp');
  await expect(menu(page).getByRole('link', { name: 'Hello' })).toHaveAttribute(
    'aria-current',
    'page',
  );
});

test('the theme is kept', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await page.goto('/#/settings');
  const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  const light = await background();
  await page.getByRole('radio', { name: 'Dark' }).check();
  expect(await background()).not.toBe(light);
  await page.reload();
  await expect(page.getByRole('radio', { name: 'Dark' })).toBeChecked();
  expect(await background()).not.toBe(light);
  await page.getByRole('radio', { name: 'As the system' }).check();
  expect(await background()).toBe(light);
});

for (const [name, width, height] of [
  ['1,024 pixels', 1024, 700],
  ['1,280 pixels at 200% zoom', 640, 400],
  ['1,024 pixels at 200% zoom', 512, 350],
] as const) {
  test(`nothing of the frame is cut off: ${name}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto('/#/settings');
    await expect(page.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
    const tooWide = () =>
      page.evaluate(() => {
        const root = document.documentElement;
        return root.scrollWidth - root.clientWidth;
      });
    expect(await tooWide()).toBeLessThanOrEqual(0);
    const button = page.getByRole('button', { name: 'Menu', exact: true });
    if (width >= 1024) {
      await expect(button).toBeHidden();
      await expect(menu(page)).toBeVisible();
      return;
    }
    await expect(menu(page)).toBeHidden();
    await button.press('Enter');
    await expect(menu(page).getByRole('link').first()).toBeFocused();
    await expectAccessible(page);
    await page.keyboard.press('Escape');
    await expect(menu(page)).toBeHidden();
    await expect(button).toBeFocused();
    await button.press('Enter');
    await menu(page).getByRole('link', { name: 'Hello' }).press('Enter');
    await expect(page.getByRole('heading', { name: 'Hello' })).toBeFocused();
    await expect(menu(page)).toBeHidden();
    expect(await tooWide()).toBeLessThanOrEqual(0);
  });
}
