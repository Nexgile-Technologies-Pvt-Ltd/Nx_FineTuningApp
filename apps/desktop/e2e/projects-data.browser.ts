import { readFileSync } from 'node:fs';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';

/**
 * Lost and long rows on the tab "Data" of a model line. The project and the line are real. The
 * answers about rows are played, from the made-up numbers in fixtures/charts.
 */

const fixture = (name: string) =>
  JSON.parse(
    readFileSync(new URL(`../../../fixtures/charts/${name}.json`, import.meta.url), 'utf8'),
  );
const LENGTHS = fixture('row-lengths');
const STEPS = fixture('row-steps');
const VERSION = '01a00000-0000-7000-8000-000000000001';

test.beforeEach(async ({ request }) => {
  const status = await (await request.get('/api/v1/core/status')).json();
  const projects = status.modules.find((it: { name: string }) => it.name === 'projects');
  test.skip(projects?.source !== 'real', 'The module `projects` is switched off.');
});

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

interface Played {
  steps: unknown;
  /** The models whose tokens were counted. */
  counted: Set<string>;
  /** What is asked for, to see that each change reaches the engine. */
  asked: URLSearchParams[];
}

/** Opens the tab for a new line with one dataset version. */
async function openData(page: Page): Promise<Played> {
  const played: Played = { steps: STEPS, counted: new Set(), asked: [] };
  const post = async (path: string, data: object) =>
    (await page.request.post(`/api/v1/${path}`, { data })).json();
  const owner_name = 'Dana (made up)';
  const project = await post('projects', {
    name: `Sample: Data ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Insurance',
    owner_name,
  });
  const line = await post(`projects/${project.id}/lines`, {
    name: 'Claims triage',
    task_description: 'Sort claims by urgency.',
    owner_name,
  });

  await page.route('**/api/v1/datasets/versions?*', (route) =>
    route.fulfill({
      json: {
        items: [
          { id: VERSION, dataset_name: 'Sample claims', number: 3, digest: null, line_id: line.id },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.route('**/api/v1/catalogue/models?*', (route) =>
    route.fulfill({
      json: {
        items: ['here', 'away'].map((id) => ({ id, name: `Sample ${id}`, sample_data: true })),
        next_cursor: null,
      },
    }),
  );
  await page.route('**/api/v1/projects/lines/*/row-steps?*', (route) =>
    route.fulfill({ json: played.steps }),
  );
  await page.route('**/api/v1/projects/lines/*/row-steps/items?*', (route) =>
    route.fulfill({
      json: {
        items: [
          {
            id: '1',
            name: 'Sample row 1',
            reasons: ['The passage does not support the answer', 'Rejected by a reviewer'],
            screen_path: '/datasets?made-up=1',
          },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.route('**/api/v1/projects/token-lengths/rows?*', (route) => {
    played.asked.push(new URL(route.request().url()).searchParams);
    return route.fulfill({
      json: {
        items: [
          {
            row_id: 'r1',
            position: 4711,
            tokens: 9120,
            answer_starts: 8800,
            screen_path: '/datasets/versions/v?row=r1',
          },
        ],
        next_cursor: null,
      },
    });
  });
  await page.route(/\/projects\/token-lengths(\?|$)/, (route) => {
    if (route.request().method() === 'POST') {
      played.counted.add(route.request().postDataJSON().model_id);
      return route.fulfill({ status: 202, json: { job_id: VERSION } });
    }
    const asked = new URL(route.request().url()).searchParams;
    played.asked.push(asked);
    const model = asked.get('model_id') ?? '';
    return route.fulfill({
      json: {
        version: {
          id: VERSION,
          name: 'Sample claims',
          number: 3,
          is_draft: true,
          line_id: line.id,
          is_sample_data: true,
        },
        model: { id: model, name: `Sample ${model}`, context_length: 32_768 },
        missing:
          model === 'away'
            ? {
                code: 'catalogue.not_here',
                detail: 'Sample away is not on this computer.',
                next_step: 'Download it from the catalogue.',
              }
            : null,
        job_id: null,
        failed: null,
        count: played.counted.has(model) ? countFor(Number(asked.get('limit_tokens'))) : null,
      },
    });
  });
  await page.goto(`/#/projects/lines/${line.id}?project=${project.id}&view=data`);
  return played;
}

/** The numbers of the fixture for its own limit, and two easy cases for others. */
function countFor(limit: number) {
  if (limit === LENGTHS.limit) return LENGTHS;
  const rows =
    limit >= LENGTHS.longest
      ? { whole: 5000, answer_cut: 0, no_answer: 0 }
      : { whole: 0, answer_cut: 1000, no_answer: 4000 };
  return { ...LENGTHS, limit, rows, groups: [{ at_least: 1, at_most: LENGTHS.longest, rows }] };
}

test('shows which rows a limit cuts, for each base model and limit', async ({ page }) => {
  const played = await openData(page);
  const model = page.getByLabel('Base model');

  await model.selectOption('Sample away (sample data)');
  await expect(page.getByText('The files of Sample away are not on this computer')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Download the model' })).toHaveAttribute(
    'href',
    /\/catalogue\/models\/away$/,
  );

  // Choosing a model is enough to count its tokens.
  await model.selectOption('Sample here (sample data)');
  const chart = page.locator('[data-chart="row-lengths"]');
  await expect(chart.getByRole('heading')).toHaveText(
    '150 of 5,000 rows are longer than 2,048 tokens: 125 lose the end of the answer, and 25 lose all of it',
  );
  await expect(chart).toContainText('These numbers are made up');
  await expectAccessible(page);

  // Rows without any answer are listed apart from rows with a cut answer.
  await page.getByRole('button', { name: 'Open the 25 rows without any answer' }).click();
  const panel = page.getByRole('dialog', { name: 'Rows without any answer' });
  await expect(panel.getByRole('link', { name: 'Row 4,712' })).toBeVisible();
  expect(played.asked.at(-1)?.get('fate')).toBe('no_answer');
  await expectAccessible(page);
  await page.keyboard.press('Escape');
  await expect(
    page.getByRole('button', { name: 'Open the 125 rows with a cut answer' }),
  ).toBeVisible();

  // A bar opens its own rows only.
  await chart.getByRole('listbox').focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('dialog[open]').getByRole('link')).toBeVisible();
  expect(Object.fromEntries(played.asked.at(-1) ?? [])).toMatchObject({
    fate: 'whole',
    at_least: '1',
    at_most: '128',
  });
  await page.keyboard.press('Escape');

  const limit = page.getByLabel('Length limit');
  await limit.fill('0');
  await expect(page.getByText('Enter a whole number from 8 to 1,048,576.')).toBeVisible();
  await limit.fill('64');
  await expect(chart.getByRole('heading')).toHaveText(
    'Training would be pointless: every row is longer than the limit of 64 tokens',
  );
  await page.getByRole('button', { name: 'Try a limit of 9,120' }).click();
  await expect(chart.getByRole('heading')).toHaveText(/^No row is cut/);
  await expect(limit).toHaveValue('9120');

  // The address holds the choices.
  await page.reload();
  await expect(limit).toHaveValue('9120');
  await expect(chart.getByRole('heading')).toHaveText(/^No row is cut/);
});

test('shows where rows were lost, and every reason of a lost row', async ({ page }) => {
  await openData(page);
  const chart = page.locator('[data-chart="row-steps"]');
  await expect(chart.getByRole('heading')).toContainText('2,310 of 3,200 rows stay');
  await page.getByRole('button', { name: 'Open the 640 rows of the largest loss' }).click();
  const panel = page.getByRole('dialog', { name: 'The passage does not support the answer' });
  await expect(panel).toContainText(
    'The passage does not support the answer. Also: Rejected by a reviewer',
  );
  await expectAccessible(page);
  await page.keyboard.press('Escape');

  // The table says what each step counts.
  await chart.getByRole('button', { name: 'Show as table' }).click();
  await expect(chart.getByRole('grid')).toContainText('1,200 of 1,310 passages stay');
});

test('names the steps that did not count, and numbers that do not fit', async ({ page }) => {
  const played = await openData(page);
  const [first, second] = STEPS.steps;
  played.steps = {
    steps: [first, { ...second, too_many: 3 }],
    missing: [{ module: 'datasets', title: 'Datasets', reason: '“Datasets” does not count yet.' }],
  };
  await page.reload();
  await expect(page.getByText('“Datasets” does not count yet.')).toBeVisible();
  await expect(page.getByText('3 documents too many.', { exact: false })).toBeVisible();
});
