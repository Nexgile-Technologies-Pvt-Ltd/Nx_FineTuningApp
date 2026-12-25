import { expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * Tuning jobs in the format of OpenAI (INT-6): a person says what a script cannot say, then a job
 * of a script shows up by itself and says what it waits for. All names and texts are made up.
 */
const NAME = 'gpt-4.1-mini-2025-04-14';
const ROWS = Array.from({ length: 12 }, (_, n) =>
  JSON.stringify({
    messages: [
      { role: 'user', content: `Sample: claim ${n}, a train ride. Which kind is it?` },
      { role: 'assistant', content: 'travel' },
    ],
  }),
).join('\n');

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const real = status.modules.filter((it: { source: string }) => it.source === 'real');
  const names = real.map((it: { name: string }) => it.name);
  const off = ['projects', 'datasets', 'training', 'api'].filter((it) => !names.includes(it));
  test.skip(
    off.length > 0,
    `Switched off: ${off.join(', ')}. \`nx e2e --enable MODULE\` switches one on.`,
  );
});

const SHOTS = process.env.NX_SHOTS;
/** A picture for a person, when `NX_SHOTS` names a folder. */
async function picture(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
}

async function send(page: Page, path: string, data: object) {
  const answer = await page.request.post(`/api/v1${path}`, { data });
  if (!answer.ok()) throw new Error(`${path}: ${answer.status()} ${await answer.text()}`);
  return answer.json();
}

test('a person makes a model line ready for scripts, and sees what a job waits for', async ({
  page,
}) => {
  const project = await send(page, '/projects', {
    name: `Sample: Scripts ${Date.now()}`,
    business_unit: 'Sample: Claims',
    owner_name: 'Dana (made up)',
  });
  const line = await send(page, `/projects/${project.id}/lines`, {
    name: 'Claims',
    task_description: 'Say which kind of cost a claim is',
    owner_name: 'Dana (made up)',
  });
  const address = `/#/api/tuning?project=${project.id}&line=${line.id}`;
  await page.goto(address);
  await expect(page.getByText('No job can start yet')).toBeVisible();
  await expect(page.getByText(`/api/v1/api/openai/${line.id}`)).toBeVisible();

  await page.getByRole('button', { name: 'Add a name' }).click();
  await page.getByLabel('Name in the script').fill(NAME);
  const models = page.getByLabel('Model that is trained');
  const free = models.locator('option:not([disabled])').first();
  await models.selectOption((await free.getAttribute('value')) ?? '');
  await page.getByRole('radio', { name: 'People' }).check();
  await page.getByLabel('What allows you to use the data').fill('Our own data');
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('No job can start yet')).toBeHidden();
  await page.reload();
  await expect(page.getByLabel('Name in the script')).toHaveValue(NAME);

  const place = `/api/v1/api/openai/${line.id}`;
  const file = await page.request.post(`${place}/files`, {
    multipart: {
      purpose: 'fine-tune',
      file: { name: 'claims.jsonl', mimeType: 'application/jsonl', buffer: Buffer.from(ROWS) },
    },
  });
  expect(file.status(), await file.text()).toBe(200);
  const order = { model: NAME, training_file: (await file.json()).id, suffix: 'claims' };
  const job = await page.request.post(`${place}/fine_tuning/jobs`, { data: order });
  expect(job.status(), await job.text()).toBe(200);
  // The page asks again by itself.
  await expect(page.getByText('Waits for you')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole('link', { name: 'Open the page' })).toBeVisible();
  await picture(page, 'tuning');

  expect(await checkScreen(page, address)).toEqual([]);
  if (SHOTS) {
    await page.goto('/#/api/guide/openai.md');
    await expect(page.getByRole('heading', { name: 'Tuning jobs of OpenAI' })).toBeVisible();
    await picture(page, 'guide-openai');
    await page.goto('/#/api/guide/agents.md');
    await expect(page.getByRole('heading', { name: 'Coding agents' })).toBeVisible();
    await picture(page, 'guide-agents');
  }
});
