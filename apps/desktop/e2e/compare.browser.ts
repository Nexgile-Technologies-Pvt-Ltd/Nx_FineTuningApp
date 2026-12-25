import { readFileSync } from 'node:fs';
import { expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * The view "Compare" of a model line. The project and the line are real. The comparisons are
 * played, from the made-up models in fixtures/compare: v5 in 4 bits loses on dental claims, the
 * student repeats the mistakes of its teacher there, and the adapter v3 changed layer 13 most.
 */
const read = (name: string) =>
  JSON.parse(
    readFileSync(new URL(`../../../fixtures/compare/${name}.json`, import.meta.url), 'utf8'),
  ).value;
const BUILDS = read('precisions');
const TAUGHT = read('student-and-teacher');
const LAYERS = read('layer-changes');

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const projects = status.modules.find((it: { name: string }) => it.name === 'projects');
  test.skip(projects?.source !== 'real', 'The module `projects` is switched off.');
});

/** The address of the view for a new line. */
async function newLine(page: Page): Promise<string> {
  const post = async (path: string, data: object) =>
    (await page.request.post(`/api/v1/${path}`, { data })).json();
  const owner_name = 'Dana (made up)';
  const project = await post('projects', {
    name: `Sample: Compare ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Insurance',
    owner_name,
  });
  const line = await post(`projects/${project.id}/lines`, {
    name: 'Claims triage',
    task_description: 'Sort claims by urgency.',
    owner_name,
  });
  return `/#/projects/lines/${line.id}?project=${project.id}&view=compare`;
}

/** Forty made-up questions. The original gets them all right, and v5 every second one. */
const cases = (url: string) => {
  const isSmall = url.includes(BUILDS.builds[2].run_id);
  return {
    items: Array.from({ length: 40 }, (_, index) => ({
      case_id: `case-${index}`,
      question: `Sample question ${index}: is this treatment covered?`,
      slice: 'Dental claims',
      importance: 'normal',
      critical: false,
      results: { subject: isSmall && index % 2 === 0 ? 'failed' : 'passed' },
      disagree: false,
    })),
    next_cursor: null,
    total: 40,
    hidden_blind_cases: 20,
  };
};

async function open(page: Page, builds: object = BUILDS): Promise<string> {
  await page.route('**/api/v1/projects/lines/*/precisions*', (route) =>
    route.fulfill({ json: builds }),
  );
  await page.route('**/api/v1/projects/lines/*/student-and-teacher*', (route) =>
    route.fulfill({ json: TAUGHT }),
  );
  await page.route('**/api/v1/projects/lines/*/layers*', (route) => {
    const query = new URL(route.request().url()).searchParams;
    const asked = [query.get('version_id'), query.get('against_id')];
    const changes = LAYERS.changes.filter((it: { version_id: string }) =>
      asked.includes(it.version_id),
    );
    return route.fulfill({ json: { ...LAYERS, changes } });
  });
  await page.route('**/api/v1/evaluation/runs/*/cases*', (route) =>
    route.fulfill({ json: cases(route.request().url()) }),
  );
  const address = await newLine(page);
  await page.goto(address);
  await expect(page.locator('[data-chart="teacher-steps"] canvas')).toBeVisible();
  return address;
}

const chart = (page: Page, id: string) => page.locator(`[data-chart="${id}"]`);

test('a lost category leads to the cases that only the original got right, with the keyboard', async ({
  page,
}) => {
  await open(page);
  const scores = chart(page, 'precision-scores');
  await expect(scores).toContainText(
    '“Dental claims” loses most: 66.7% of the cases pass in 4 bits, instead of 90% in 16 bits',
  );
  await scores.getByRole('listbox').focus();
  // The category below "All cases", and there the third build.
  for (const key of ['Home', 'ArrowDown', 'ArrowRight', 'ArrowRight'])
    await page.keyboard.press(key);
  await expect(scores.getByRole('option')).toContainText('4 bits, v5');
  await expect(scores.getByRole('option')).toContainText('Dental claims');
  await page.keyboard.press('Enter');
  const dialog = page.locator('dialog[open]');
  await expect(
    dialog.getByRole('heading', { name: 'Only v3 is right: Dental claims' }),
  ).toBeVisible();
  await expect(dialog).toContainText('20 cases. A result opens the answer.');
  await expect(dialog).toContainText('20 cases of the blind part count too');
});

test('a build without a test keeps its place, and the dialog says what the test uses', async ({
  page,
}) => {
  const [full, eight, four] = BUILDS.builds;
  await open(page, {
    ...BUILDS,
    builds: [
      full,
      eight,
      {
        ...four,
        state: 'not_tested',
        reason: 'It has not been tested.',
        run_id: null,
        score: null,
        slices: [],
      },
    ],
  });
  await page.route('**/api/v1/evaluation/runs/*', (route) =>
    route.fulfill({ json: { run: { subject: { settings: null } } } }),
  );
  await expect(chart(page, 'precision-scores')).toContainText('Test v5 too.');
  await page.getByRole('button', { name: 'Run test for v5' }).click();
  await expect(page.locator('dialog[open]')).toContainText(
    'Sample: Claims triage cases, version 2',
  );
  await expect(page.locator('dialog[open]')).toContainText('answered the blind part');
});

test('two adapters beside each other, down to the modules of a layer, with the keyboard', async ({
  page,
}) => {
  await open(page);
  const layers = chart(page, 'layer-changes');
  await expect(layers).toHaveCount(0);
  await page.getByLabel('Version to look at').selectOption({ label: 'v3, an adapter' });
  await expect(layers).toContainText('v3 changed layer 13 most');
  await page.getByLabel('Compare with').selectOption('v2');
  await expect(layers).toContainText('v3 changed the model 2.2 times as much as v2');
  for (const one of [layers, chart(page, 'module-changes')])
    await expect(one).toContainText('It does not explain why the model answers as it does');
  await layers.getByRole('listbox').focus();
  await page.keyboard.press('End');
  await page.keyboard.press('Enter');
  const dialog = page.locator('dialog[open]');
  await expect(dialog.getByRole('heading', { name: /^Layer 15 in v[23]$/ })).toBeVisible();
  await expect(dialog.getByRole('grid')).toContainText('self_attn.q_proj');
});

test('a chart goes into the evidence pack of its version, with its picture and its numbers', async ({
  page,
}) => {
  await open(page);
  const sent: Array<{ url: string; body: Record<string, string> }> = [];
  await page.route('**/api/v1/registry/versions/*/charts', (route) => {
    sent.push({ url: route.request().url(), body: route.request().postDataJSON() });
    return route.fulfill({ status: 201, json: {} });
  });
  await page.getByLabel('Version to look at').selectOption({ label: 'v3, an adapter' });
  for (const id of ['precision-scores', 'teacher-steps', 'layer-changes']) {
    await chart(page, id).getByRole('button', { name: 'Export' }).click();
    await page.getByRole('menuitem', { name: 'Attach to evidence pack' }).click();
    await expect(page.getByText('Attached to the evidence pack.').first()).toBeVisible();
    await expect.poll(() => sent.at(-1)?.body.chart_id).toBe(id);
    const { url, body } = sent.at(-1) ?? { url: '', body: {} };
    expect(url).toContain(`/versions/${BUILDS.version_id}/charts`);
    expect(
      Buffer.from(body.png_base64 ?? '', 'base64')
        .subarray(1, 4)
        .toString(),
    ).toBe('PNG');
    await expect(chart(page, id)).toContainText(body.finding ?? 'no finding');
    // Whoever reads the pack must see that these numbers are made up.
    expect(body.table_csv).toContain('made up');
  }
});

test('the view follows the rules of WCAG 2.2 AA', async ({ page }) => {
  const [first, second] = LAYERS.changes;
  const address = `${await open(page)}&layers=${first.version_id}&against=${second.version_id}`;
  await page.goto(address);
  await expect(chart(page, 'module-changes').locator('canvas')).toBeVisible();
  expect(await checkScreen(page, address)).toEqual([]);
});
