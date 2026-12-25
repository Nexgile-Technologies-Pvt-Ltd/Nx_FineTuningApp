import { expect, test } from '@playwright/test';

test('a banner names the parts that give made-up data', async ({ page }) => {
  await page.route('**/api/v1/core/status', async (route) => {
    const answer = await route.fetch();
    await route.fulfill({
      response: answer,
      json: { ...(await answer.json()), sample_data_from: ['pricing', 'sources'] },
    });
  });
  await page.goto('/');
  await expect(page.getByText(/made-up data: pricing, sources/)).toBeVisible();
});

test('there is no banner when all data is real', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Hello' })).toBeVisible();
  await expect(page.getByText(/made-up data/)).toHaveCount(0);
});
