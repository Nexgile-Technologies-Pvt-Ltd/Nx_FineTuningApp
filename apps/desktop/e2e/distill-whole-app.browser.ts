import { expect, test } from '@playwright/test';
import { fillWorkspace } from './sample-workspace';

/**
 * The plan of a distillation in the whole app, with every real module (#113). A new workspace has
 * no files of a model and no fit check, so nothing can start: the plan has to say all of it at
 * once. The way from the start to the report, with models that answer, is in distill.browser.ts.
 */
const NEEDED = ['projects', 'catalogue', 'compute', 'evaluation', 'fit', 'training', 'distill'];

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const real = status.modules.filter((it: { source: string }) => it.source === 'real');
  const names = real.map((it: { name: string }) => it.name);
  const off = NEEDED.filter((it) => !names.includes(it));
  test.skip(
    off.length > 0,
    `Switched off: ${off.join(', ')}. \`nx e2e --enable MODULE\` switches one on.`,
  );
});

test('the plan says at once everything that is in the way', async ({ page, request }) => {
  const known = await fillWorkspace(request);
  const line = known.get('/projects/lines/:id')?.match(/lines\/([^?]+)/)?.[1];
  await page.goto(`/#/distill/new?project=${known.get('project')}&line=${line}`);
  await page
    .getByRole('group', { name: 'Teacher' })
    .getByRole('radio', { name: /^Granite 4\.2 8B/ })
    .press('Space');
  await page
    .getByRole('group', { name: 'Student' })
    .getByRole('radio', { name: /^Granite 4\.2 3B/ })
    .press('Space');

  await page.getByRole('button', { name: 'Add prompts' }).press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Add prompts' });
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'Sample questions.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(
      Array.from({ length: 200 }, (_, n) => `Sample question ${n} about a claim?`).join('\n'),
    ),
  });
  await dialog.getByRole('button', { name: 'Add prompts' }).press('Enter');
  await expect(page.getByText('200 prompts. Nothing was left out.')).toBeVisible();

  await page.getByLabel('Budget', { exact: true }).fill('25');
  await page.getByLabel('Budget', { exact: true }).press('Enter');
  await expect(page.getByRole('heading', { name: 'Plan', exact: true })).toBeFocused();
  await expect(page.getByText(/^Granite 4\.2 3B learns from Granite 4\.2 8B/)).toBeVisible();
  await expect(page.getByText(/^The files of .*Granite 4\.2 3B.* not on this/)).toBeVisible();
  await expect(page.getByText(/^Nobody has checked yet whether tuning is worth it/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start the distillation' })).toBeDisabled();

  await page.getByRole('button', { name: 'Show the run file' }).press('Enter');
  await expect(page.getByText('schema: nx.run/v1')).toBeVisible();
});
