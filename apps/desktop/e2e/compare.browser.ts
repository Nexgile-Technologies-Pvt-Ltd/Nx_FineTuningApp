import { readFileSync } from 'node:fs';
import { expect, type Page, test } from '@playwright/test';
import { checkScreen } from './wcag';

/**
 * The view "Compare" of a model line. The project and the line are real. The comparisons are
 * played, from the made-up models in fixtures/compare: v5 in 4 bits loses on dental claims, and the
 * student repeats the mistakes of its teacher there.
 */
const read = (name: string) =>
  JSON.parse(
    readFileSync(new URL(`../../../fixtures/compare/${name}.json`, import.meta.url), 'utf8'),
  ).value;
const BUILDS = read('precisions');
const TAUGHT = read('student-and-teacher');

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

test('the view follows the rules of WCAG 2.2 AA', async ({ page }) => {
  const address = await open(page);
  expect(await checkScreen(page, address)).toEqual([]);
});
