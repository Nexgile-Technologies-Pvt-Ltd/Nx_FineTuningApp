import { expect, type Page, test } from '@playwright/test';

// The screens ask again now and then, so a question can be on its way when a test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

async function saySampleDataFrom(page: Page, modules: string[]) {
  await page.route('**/api/v1/core/status', async (route) => {
    const answer = await route.fetch();
    const json = { ...(await answer.json()), sample_data_from: modules };
    await route.fulfill({ response: answer, json });
  });
}

test('a banner names the parts that give made-up data', async ({ page }) => {
  await saySampleDataFrom(page, ['pricing', 'sources']);
  await page.goto('/');
  await expect(page.getByText(/made-up data: pricing, sources/)).toBeVisible();
});

test('there is no banner when all data is real', async ({ page }) => {
  await saySampleDataFrom(page, []);
  await page.goto('/#/hello');
  await expect(page.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await expect(page.getByText(/made-up data/)).toHaveCount(0);
});
