import { readFileSync } from 'node:fs';
import AxeBuilder from '@axe-core/playwright';
import { type APIRequestContext, expect, type Page, test } from '@playwright/test';

/**
 * The page of each verdict of the fit check, and an override from its first day to its end. Everything is
 * made up. The seven answers come from the real rules (`engine/nx_engine/modules/fit/tests/samples.py`)
 * and are played, because the facts behind them need a tested model. The override runs on the real engine.
 */

interface Sample {
  verdict: {
    id: string;
    headline: string;
    is_no: boolean;
    decided_by: { rule: string; title: string; detail: string };
    next_step: { text: string; action: string };
  };
  start: Record<string, unknown>;
}
const { answers } = JSON.parse(
  readFileSync(new URL('../../../fixtures/fit/verdicts.json', import.meta.url), 'utf8'),
) as { answers: Record<string, Sample> };

async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(', ')}`)).toEqual([]);
}

async function newLine(request: APIRequestContext): Promise<{ project: string; line: string }> {
  const post = async (path: string, data: object) => {
    const answer = await request.post(`/api/v1/projects${path}`, { data });
    expect(answer.ok(), await answer.text()).toBe(true);
    return ((await answer.json()) as { id: string }).id;
  };
  const project = await post('', {
    name: `Sample: Fit ${Date.now()}${Math.floor(Math.random() * 1000)}`,
    business_unit: 'Sample: Insurance',
    owner_name: 'Dana (made up)',
  });
  const line = await post(`/${project}/lines`, {
    name: 'Sample letters',
    task_description: 'Sort letters by topic.',
    owner_name: 'Dana (made up)',
  });
  return { project, line };
}

for (const [name, { verdict, start }] of Object.entries(answers)) {
  test(`the page of the verdict ${name} says why, and what to do next`, async ({
    page,
    request,
  }) => {
    const { project, line } = await newLine(request);
    await page.route('**/api/v1/fit/start-check?*', (route) => route.fulfill({ json: start }));
    await page.route('**/api/v1/fit/verdicts?*', (route) => route.fulfill({ json: [verdict] }));
    await page.goto(`/#/fit?project=${project}&line=${line}`);

    await expect(page.getByText(/^Decided .+ ago, /)).toBeVisible();
    if (verdict.is_no) {
      // the answer, the rule, the number behind it and the next step, before any click
      const answer = page.getByRole('group', { name: verdict.headline });
      for (const words of [
        verdict.decided_by.title,
        verdict.decided_by.detail,
        verdict.next_step.text,
      ])
        await expect(answer.getByText(words)).toBeInViewport();
      await expect(answer.getByText(/\d/).first()).toBeInViewport();
      await expect(answer.getByRole('button', { name: 'Overrule this' })).toBeVisible();
    } else {
      await expect(page.getByText(verdict.headline).first()).toBeInViewport();
      await expect(page.getByText('A run may start.')).toBeInViewport();
      await expect(page.getByRole('button', { name: 'Overrule this' })).toHaveCount(0);
    }
    // never a name of the program in place of words
    await expect(page.getByRole('main')).not.toContainText(verdict.decided_by.rule);
    await expect(page.getByRole('main')).not.toContainText(/\b(improve|use|not|no|fine)_[a-z]/);
    await expect(page.getByRole('button', { name: /delete/i })).toHaveCount(0);
    await expectAccessible(page);
  });
}

test('a “no” goes out as a file, is overruled until a day, and blocks again', async ({
  page,
  request,
}) => {
  const { project, line } = await newLine(request);
  await page.goto(`/#/fit?project=${project}&line=${line}`);
  await expect(page.getByRole('group', { name: 'No run may start' })).toBeVisible();
  const choose = (question: string, answer: string) =>
    page.getByRole('group', { name: question }).getByLabel(answer, { exact: true }).check();
  await choose('How many kinds of work is this?', 'One kind of work');
  await choose('Does each answer have to name its source?', 'Yes');
  await page.getByRole('button', { name: 'Decide' }).click();
  const no = page.getByRole('group', { name: /^Do not fine-tune\. Give the model your documents/ });
  await expect(no.getByText('No answer has to name its source')).toBeVisible();
  await expect(page.getByText(/^Decided today/)).toBeVisible();

  const [file] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: 'Save as a web page' }).click(),
  ]);
  expect(file.suggestedFilename()).toMatch(/^Fit check Sample letters \d{4}-\d\d-\d\d\.html$/);
  const sent = await page.context().newPage();
  await sent.setContent(readFileSync(await file.path(), 'utf8'));
  await expect(sent.getByRole('heading', { level: 1 })).toHaveText(/^Do not fine-tune\./);
  await expect(sent.getByText('The rule that failed')).toBeVisible();
  await expectAccessible(sent);
  await sent.close();

  // without a reason there is no override
  await no.getByRole('button', { name: 'Overrule this' }).press('Enter');
  const dialog = page.getByRole('dialog');
  const overrule = dialog.getByRole('button', { name: 'Overrule the “no”' });
  await dialog.getByLabel('Who answers for this').fill('Sample Approver');
  await dialog.getByLabel('Main reason').selectOption('privacy');
  await dialog.getByLabel('Last day').fill('2020-01-01');
  await overrule.click();
  await expect(dialog.getByText('Write why it is worth it.')).toBeVisible();
  await expect(dialog.getByText('Choose a day in the next 90 days.')).toBeVisible();
  await dialog.getByLabel('Why it is worth it').fill('Sample: the letters must stay here.');
  const inTenDays = new Date(Date.now() + 10 * 86_400_000).toISOString().slice(0, 10);
  await dialog.getByLabel('Last day').fill(inTenDays);
  await overrule.click();
  await expect(
    page.getByText('A run may start, because somebody overruled the “no”'),
  ).toBeVisible();

  // it stays in sight on other screens of the project, and leads back
  await page.goto(`/#/pricing?project=${project}`);
  const inTheBar = page
    .getByRole('banner')
    .getByRole('link', { name: /Sample letters: Sample App/ });
  await expect(inTheBar).toBeVisible();
  await inTheBar.press('Enter');
  await page.getByRole('button', { name: 'End the override' }).click();
  await dialog.getByLabel('Why').fill('Sample: another tool does it.');
  await dialog.getByRole('button', { name: 'End the override' }).click();
  await expect(no).toBeVisible();
  await expect(page.getByRole('grid', { name: 'Overrides' })).toContainText('Closed');
  await expect(inTheBar).toHaveCount(0);
  const start = await request.get(`/api/v1/fit/start-check?line_id=${line}`);
  expect(await start.json()).toMatchObject({ allowed: false, code: 'verdict_is_no' });
});

test('a price cut gives a new answer by itself, and the frozen baseline stays', async ({
  page,
  request,
}) => {
  const { project, line } = await newLine(request);
  const model = `sample-large-${Date.now()}`;
  const day = (ago: number) => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10);
  const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });
  const send = async (path: string, data: object) => {
    const answer = await request.post(`/api/v1${path}`, { data });
    expect(answer.ok(), await answer.text()).toBe(true);
  };
  const price = (amount: string, starts_on: string) =>
    send('/pricing/prices', {
      item: model,
      path: 'direct:sample',
      currency: 'USD',
      starts_on,
      read_on: day(0),
      source_note: 'Made up',
      rates: [{ input: amount, output: amount }],
    });
  await price('7.20', day(1));
  await send('/fit/estimates', {
    line_id: line,
    inputs: {
      volume: '2000000000',
      replaces: { model, path: 'direct:sample' },
      serving: { own_hourly: usd(4), tokens_per_second: '100000' },
      training: { low: usd(100), note: 'Made up.' },
    },
  });
  await send('/fit/verdicts', { line_id: line, answers: {} });

  await page.goto(`/#/fit?project=${project}&line=${line}&part=watch`);
  await expect(page.getByText('Nothing has changed enough for a new check.')).toBeVisible();
  await page.getByRole('button', { name: 'Freeze the baseline' }).press('Enter');
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('$14,400.00');
  await expectAccessible(page);
  await dialog.getByRole('button', { name: 'Freeze it for good' }).press('Enter');
  await expect(page.getByText('Baseline 1, frozen on')).toBeVisible();

  // the open screen shows what the engine found, without a click
  await price('1.00', day(0));
  const bar = page
    .getByRole('banner')
    .getByRole('link', { name: /^Sample letters: The answer is/ });
  await expect(bar).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole('grid', { name: 'Checks so far' })).toContainText('fell by 86%');
  await expect(page.getByText('The baseline keeps the price of its day.')).toBeVisible();
  await expectAccessible(page);
  await page.getByRole('button', { name: 'I have read this' }).press('Enter');
  await expect(bar).toHaveCount(0);
  await expect(page.getByRole('grid', { name: 'Checks so far' })).not.toContainText('not yet');

  // the older answer ended there, so the app has checked it. Nobody had measured anything.
  await page.getByRole('button', { name: 'All answers of the project' }).press('Enter');
  await expect(
    page.getByRole('heading', { name: 'How often the fit check was right' }),
  ).toBeVisible();
  const counted = page.getByRole('grid', { name: /^Rules, version \d+ \(in use now\)$/ });
  await expect(counted).toContainText('No percentage: 0 of the 10 cases that it needs');
  const every = page.getByRole('grid', { name: 'Every answer' });
  await expect(every).toContainText('Cannot be judged');
  await expect(every).toContainText('Not checked yet');
  await expectAccessible(page);
  await every.getByText('Cannot be judged').click();
  const both = page.getByRole('grid', { name: 'Expected and measured' });
  await expect(both).toContainText('2B tokens a month');
  await expect(both).toContainText('Not measured');
  await expectAccessible(page);
});
