/**
 * Scenario 10: distillation. An approved open teacher trains a smaller student from prompts alone,
 * and the report compares both with the untuned student (#213).
 *
 * The models are played, so the numbers prove the path and say nothing about real models.
 */
import { expect, unwrap } from '../support/app';
import type { Page } from '../support/playwright.mjs';
import { CASES, PLANS, PROMPTS, samplePrompts, TEACHER } from './models';
import {
  DOLLARS_FOR_AN_ANSWER,
  look,
  STUDENT_ID,
  startByProgram,
  TEACHER_ID,
  test,
  untilItStops,
} from './prepare';

test.describe.configure({ mode: 'serial', timeout: 120_000 });

const dollars = (answers: number) => `$${(answers * DOLLARS_FOR_AN_ANSWER).toFixed(2)}`;
const passed = (right: number) => {
  const percent = ((100 * right) / CASES).toLocaleString('en', { maximumFractionDigits: 1 });
  return `${right} of ${CASES} (${percent}%)`;
};
/** What the student learns from: the good answers. From 20 on, 5% of them watch its training. */
const rowsOf = (declined: number) => {
  const kept = PROMPTS - declined;
  return kept < 20 ? kept : kept - Math.round(kept * 0.05);
};
const stepOf = (screens: Page, title: string) =>
  screens.getByRole('region', { name: 'Steps' }).getByRole('listitem').filter({ hasText: title });
const fourModels = (screens: Page, name: string) =>
  screens
    .getByRole('grid', { name: 'The four models on the same test' })
    .getByRole('row', { name: new RegExp(`^${name}`) });

let motorRun = '';

test('a teacher, a student, prompts without answers and a budget are enough', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const line = world.lines.Motor;
  // Nobody has written an answer: the line has no dataset, and the file holds questions only.
  const query = { project_id: line.projectId, line_id: line.id };
  const before = await unwrap(engine.GET('/api/v1/datasets/versions', { params: { query } }));
  expect(before.items).toEqual([]);

  await goTo(`/distill?project=${line.projectId}&line=${line.id}`);
  await screens.getByRole('button', { name: 'Start a distillation' }).click();
  for (const [role, model_id] of [
    ['Teacher', TEACHER_ID],
    ['Student', STUDENT_ID],
  ] as const) {
    const path = { params: { path: { model_id } } };
    const { name } = await unwrap(engine.GET('/api/v1/catalogue/models/{model_id}', path));
    await screens.getByLabel(`Search in ${role.toLowerCase()}`).fill(name);
    const choices = screens.getByRole('group', { name: role, exact: true });
    // A model whose terms forbid it could not be chosen here, see scenario 3.
    await choices.getByRole('radio', { name, exact: true }).check();
  }
  await screens.getByRole('button', { name: 'Add prompts' }).click();
  const dialog = screens.getByRole('dialog', { name: 'Add prompts' });
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'Made-up questions.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(samplePrompts('Motor').join('\n')),
  });
  await dialog.getByRole('button', { name: 'Add prompts' }).click();
  await expect(screens.getByText(`${PROMPTS} prompts. Nothing was left out.`)).toBeVisible();
  await screens.getByLabel('Budget', { exact: true }).fill('50');
  await screens.getByLabel('Currency').fill('USD');

  await screens.getByRole('button', { name: 'Show the plan' }).click();
  await expect(screens.getByRole('heading', { name: 'Plan', exact: true })).toBeVisible();
  expect(world.models.asked).toEqual([]);
  await screens.getByRole('button', { name: 'Start the distillation' }).click();
  await expect(screens.getByRole('heading', { name: 'Steps' })).toBeVisible();
  motorRun = new URL(screens.url()).hash.split('/').at(-1) ?? '';

  // Both models answer the test first. Then a person decides whether the teacher may write.
  await expect(stepOf(screens, 'Test both models')).toContainText('Done', { timeout: 60_000 });
  expect(world.models.prompts('Motor')).toEqual([]);
  await screens.getByRole('link', { name: 'Open the decisions that are waiting' }).click();
  await screens.getByRole('grid', { name: 'Decisions' }).getByRole('row').nth(1).press('Enter');
  await expect(screens.getByRole('grid', { name: 'Evidence' })).toContainText('Licence');
  await screens.getByRole('radio', { name: 'Approve' }).check();
  await screens.getByLabel('Reason').fill('Sample: the teacher is much better in the test');
  await screens.getByRole('button', { name: 'Save the decision' }).click();
  await expect(screens.getByText('Approved').first()).toBeVisible();
  const run = await untilItStops(engine, motorRun);
  expect(run).toMatchObject({ state: 'succeeded', step: 'report' });

  // Every prompt went to the teacher once, and to nobody else.
  const asked = world.models.prompts('Motor');
  expect(asked).toHaveLength(PROMPTS);
  expect(new Set(asked.map((one) => one.model))).toEqual(new Set([TEACHER]));
});

test('the report compares the teacher, the untuned student and the distilled student', async ({
  screens,
  goTo,
}) => {
  const { teacher, untuned, distilled, declined } = PLANS.Motor;
  await goTo(`/distill/runs/${motorRun}`);
  await expect(stepOf(screens, 'Compare')).toContainText('Done');
  const row = (name: string) => fourModels(screens, name);
  await expect(row('Teacher')).toContainText(passed(teacher));
  await expect(row('Untuned student')).toContainText(passed(untuned));
  await expect(row('Untuned student')).toContainText('Clearly better');
  await expect(row('Distilled student')).toContainText(passed(distilled));
  await expect(row('Distilled student')).toContainText(`Learned from ${rowsOf(declined)} rows`);
  // There is no dataset with answers of people, so the fourth model says why it is not there.
  await expect(row('Ordinary fine-tune')).toContainText('Not possible');
  const closed = Math.round((100 * (distilled - untuned)) / (teacher - untuned));
  await expect(screens.getByText(`The student closed ${closed}% of the gap`)).toBeVisible();
});

test('the cost of the teacher is in the report, and the same in the ledger', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  await goTo(`/distill/runs/${motorRun}`);
  const cost = screens.getByRole('grid', { name: 'Cost of the teacher' });
  for (const [part, answers] of [
    ['Answering the test set', CASES],
    ['Writing the training data', PROMPTS],
    ['Together', CASES + PROMPTS],
  ] as const) {
    await expect(cost.getByRole('row', { name: new RegExp(`^${part}`) })).toContainText(
      dollars(answers),
    );
  }

  await screens.getByRole('link', { name: 'Open all costs' }).click();
  await screens.getByLabel('Add up by').selectOption('Model or GPU');
  const path = { params: { path: { model_id: TEACHER_ID } } };
  const { name } = await unwrap(engine.GET('/api/v1/catalogue/models/{model_id}', path));
  const row = screens
    .getByRole('grid', { name: 'Costs by model or gpu' })
    .getByRole('row', { name: new RegExp(`^(${name}|${TEACHER_ID})`) });
  await expect(row).toContainText(dollars(CASES + PROMPTS));

  // One entry for each question that the teacher really got.
  const query = { group_by: 'model' as const, line_id: world.lines.Motor.id };
  const { rows } = await unwrap(engine.GET('/api/v1/cost/totals', { params: { query } }));
  const asked = world.models.asked.filter((one) => one.model === TEACHER).length;
  expect(rows.find((it) => it.key === TEACHER_ID)).toMatchObject({
    entries: asked,
    open_entries: 0,
  });
  expect(asked).toBe(CASES + PROMPTS);
});

test('a teacher that is hardly better: the run stops before the teacher writes anything', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const line = world.lines.Travel;
  const run = await untilItStops(engine, await startByProgram(engine, line));
  expect(run).toMatchObject({ step: 'test', state: 'paused', code: 'gap_too_small' });
  expect(world.models.prompts('Travel')).toEqual([]);

  await goTo(`/distill/runs/${run.id}`);
  const result = screens.getByRole('region', { name: 'Test of both models' });
  await expect(result).toContainText('The teacher is not better enough to learn from.');
  await expect(result).toContainText(`passed ${PLANS.Travel.teacher} of ${CASES}`);
  await expect(result).toContainText(`passed ${PLANS.Travel.untuned} of ${CASES}`);
  // What was paid for is the test of the teacher, and nothing for the training.
  const query = { group_by: 'activity' as const, line_id: line.id };
  const { rows } = await unwrap(engine.GET('/api/v1/cost/totals', { params: { query } }));
  expect(rows.map((it) => it.key)).toEqual(['evaluation']);
});

test('more than half of the answers are rejected: the run stops and asks', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const { declined } = PLANS.Home;
  const run = await untilItStops(engine, await startByProgram(engine, world.lines.Home));
  expect(run).toMatchObject({ state: 'paused', code: 'many_rejected' });
  await goTo(`/distill/runs/${run.id}`);
  await expect(
    screens.getByText(/^\d+ of \d+ answers( so far)? were rejected, which is more than half\.$/),
  ).toBeVisible();
  // The reasons are there before a person decides.
  const counts = screens.getByRole('grid', { name: 'What became of the answers' });
  await expect(counts.getByRole('row', { name: /^Refused/ })).toBeVisible();
  const query = { line_id: world.lines.Home.id };
  expect(await unwrap(engine.GET('/api/v1/training/runs', { params: { query } }))).toEqual([]);

  // It goes on when a person says so, with the answers that are good.
  await screens.getByRole('button', { name: 'Go on in spite of it' }).click();
  await expect.poll(async () => (await look(engine, run.id)).code).not.toBe('many_rejected');
  expect(await untilItStops(engine, run.id)).toMatchObject({ state: 'succeeded' });
  await expect(fourModels(screens, 'Distilled student')).toContainText(
    `Learned from ${rowsOf(declined)} rows`,
  );
});

test('the student gets worse: the report says so first', async ({
  screens,
  goTo,
  engine,
  world,
}) => {
  const { untuned, distilled } = PLANS.Health;
  const run = await untilItStops(engine, await startByProgram(engine, world.lines.Health));
  expect(run).toMatchObject({ state: 'succeeded', step: 'report' });
  await goTo(`/distill/runs/${run.id}`);
  const result = screens.getByRole('region', { name: 'Result' });
  // The first words of the result, above the chart, the numbers and what the teacher cost.
  await expect(result.getByRole('heading', { level: 3 }).first()).toHaveText(
    'The student got worse',
  );
  await expect(result).toContainText('Do not release it.');
  await expect(fourModels(screens, 'Untuned student')).toContainText('Clearly worse');
  await expect(fourModels(screens, 'Untuned student')).toContainText(passed(untuned));
  await expect(fourModels(screens, 'Distilled student')).toContainText(passed(distilled));
});

test('two models of the catalogue on a real graphics card', async ({ evidence }) => {
  evidence.notRun('needs an NVIDIA or Apple GPU and two real models: by hand, see README.md');
});
