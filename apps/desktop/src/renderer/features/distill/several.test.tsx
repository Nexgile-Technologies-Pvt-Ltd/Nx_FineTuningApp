/** Several teachers in one distillation, each for its own categories (E13.7, #119). */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import file from '../../../../../../fixtures/distill/several-teachers.json';
import type { AnswersView, Choices, Options, Plan, PromptSet, ReportView, Run } from './data';
import {
  type Answer,
  type Answers,
  answers as plainAnswers,
  model,
  NEW,
  open,
  plan as onePlan,
  playEngine,
  prepare,
  press,
  run as oneRun,
  scoring,
  type,
  withPrompts,
} from './testing';
import type { TestView } from './TestPart';
import { problemsOf, startValues, teacherLines } from './values';
import { partInWords } from './words';

prepare();

// What the engine answers about one made-up run.
const set = file.prompts as unknown as PromptSet;
const plan = file.plan as unknown as Plan;
const run = file.run as unknown as Run;
const test = file.test as unknown as TestView;
const answers = file.answers as unknown as AnswersView;
const report = file.report as unknown as ReportView;

const OPEN = 'Sample Open Teacher 30B';
const HOSTED = 'Sample Locked Teacher';
const hosted = { ...model('sample-locked-teacher'), blocked_reason: null, blocked_next_step: null };
const options: Options = {
  ...withPrompts,
  prompt_sets: [set, ...withPrompts.prompt_sets],
  teachers: withPrompts.teachers.map((it) => (it.id === hosted.id ? hosted : it)),
};

async function start(more: Answers = {}, given: Options = options) {
  playEngine({ 'GET /options': () => [200, given], ...more });
  open(NEW);
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  type('Budget', '25');
}

function show(state: Run = run, more: Answers = {}) {
  playEngine({
    [`GET /runs/${run.id}`]: () => [200, state],
    [`GET /runs/${run.id}/test`]: () => [200, test],
    [`GET /runs/${run.id}/answers`]: () => [200, answers],
    [`GET /runs/${run.id}/report`]: () => [200, report],
    [`GET /runs/${run.id}/answers/contradictions`]: () => [200, file.contradictions],
    ...more,
  });
  open(`/distill/runs/${run.id}`, ['/datasets/versions/:id']);
}

const choicesOf = (sent: { mock: { calls: unknown[][] } }) => sent.mock.calls[0]?.[0] as Choices;

const rowsOf = async (name: string) =>
  within(await screen.findByRole('grid', { name }))
    .getAllByRole('row')
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole('gridcell')
        .map((cell) => cell.textContent),
    );

// --- the table in the form ---

it('gives a category its own teacher, and sends one line for each teacher', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, plan]);
  await start({ 'POST /plan': sent });
  fireEvent.click(screen.getByText('Other teachers for single categories'));
  type('Teacher for Sample: Travel', hosted.id);
  type('Teacher for Sample: Household', hosted.id);
  expect(screen.getByText('Other teachers for single categories (2 of 3)')).toBeTruthy();
  press('Show the plan');
  await waitFor(() => expect(sent).toHaveBeenCalledOnce());
  const body = choicesOf(sent);
  expect(body.teacher_id).toBe('sample-open-teacher');
  expect(body.teachers).toEqual([
    { teacher_id: hosted.id, categories: ['Sample: Travel', 'Sample: Household'] },
  ]);
});

it('sends no table when every category has the same teacher', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, onePlan()]);
  await start({ 'POST /plan': sent });
  press('Show the plan');
  await waitFor(() => expect(sent).toHaveBeenCalledOnce());
  expect(choicesOf(sent).teachers).toBeNull();
});

it('does not offer a teacher that its licence locks', async () => {
  await start({}, { ...options, teachers: withPrompts.teachers });
  fireEvent.click(screen.getByText('Other teachers for single categories'));
  const field = screen.getByLabelText<HTMLSelectElement>('Teacher for Sample: Travel');
  const locked = [...field.options].find((it) => it.value === hosted.id);
  expect(locked?.disabled).toBe(true);
  expect(locked?.textContent).toContain('(');
});

it('says so when the prompts have no categories', async () => {
  await start({}, withPrompts);
  fireEvent.click(screen.getByText('Other teachers for single categories'));
  expect(screen.getByText(/These prompts have no categories/)).toBeTruthy();
});

it('forgets a category that the chosen prompts do not have', () => {
  const values = { teacher: 'one', category_teachers: { Boats: 'two', 'Sample: Travel': 'two' } };
  expect(teacherLines(values, set)).toEqual([
    { teacher_id: 'two', categories: ['Sample: Travel'] },
  ]);
  expect(teacherLines({ ...values, teacher: 'two' }, set)).toEqual([]);
});

it('lets at most four teachers score', () => {
  const names = ['a', 'b', 'c', 'd'];
  const many = { ...set, categories: names.map((name) => ({ name, prompts: 10 })) };
  const values = {
    ...startValues({ ...options, prompt_sets: [many] }),
    category_teachers: Object.fromEntries(names.map((name) => [name, `teacher-${name}`])),
  };
  expect(problemsOf(values, [many]).category_teachers).toBeUndefined();
  expect(problemsOf({ ...values, method: 'on_policy' }, [many]).category_teachers).toContain(
    'At most 4 teachers',
  );
});

it('takes hosted teachers out of the table when the teacher has to score', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, onePlan()]);
  await start({ 'POST /plan': sent });
  fireEvent.click(screen.getByText('Other teachers for single categories'));
  type('Teacher for Sample: Travel', hosted.id);
  fireEvent.click(screen.getByLabelText('It scores the answers of the student (on-policy)'));
  press('Show the plan');
  await waitFor(() => expect(sent).toHaveBeenCalledOnce());
  expect(choicesOf(sent).teachers).toBeNull();
});

// --- the plan ---

it('shows the part and the cost of each teacher, and which one is locked', async () => {
  await start({ 'POST /plan': () => [200, plan] });
  press('Show the plan');
  const rows = await rowsOf('Teachers');
  expect(rows.map((row) => row.slice(1, 4))).toEqual([
    ['Everything else', '40', '150'],
    ['“Sample: Travel”', '30', '20'],
    ['“Sample: Household”', '20', '130'],
  ]);
  expect(rows[0]?.[4]).toBe('nothing');
  expect(rows[1]?.[4]).toBe('$0.04 to $1.54');
  expect(rows[2]?.[0]).toContain('Locked, so it does nothing');
  expect(screen.getByText(/20 prompts about “Sample: Household” get no answer/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Start the distillation' })).toHaveProperty(
    'disabled',
    false,
  );
});

it('offers no other teacher for everything when one of several has a problem', async () => {
  const problem = {
    code: 'distill.teacher_not_tested',
    detail: 'The test set has no case about “Sample: Travel”.',
    next_step: 'Add such cases.',
  };
  await start({
    'POST /plan': () => [
      200,
      {
        ...plan,
        can_start: false,
        problems: [problem],
        alternatives: [model('sample-open-teacher')],
      },
    ],
  });
  press('Show the plan');
  await screen.findByText(/no case about “Sample: Travel”/);
  expect(screen.queryByText('Teachers that you can use instead')).toBeNull();
});

// --- the run ---

it('shows the test of each teacher in its own categories', async () => {
  show();
  const rows = await rowsOf('Test of all models');
  expect(rows.map((row) => [row[0], row[1], row[3]])).toEqual([
    ['Teacher for everything else', OPEN, '140 of 150 (93.3%)'],
    ['Teacher for “Sample: Travel”', HOSTED, '19 of 20 (95%)'],
    ['Untuned student', 'Sample Open Student 4B', '79 of 170 (46.5%)'],
  ]);
  expect(screen.getByText(/Together they passed 159 of 170/)).toBeTruthy();
  const parts = await rowsOf('All models by category');
  expect(parts[0]?.[2]).toBe(`19 of 20 (95%)${HOSTED}`);
});

it('names the teacher of each answer, and says when one was locked', async () => {
  show(run, {
    [`GET /runs/${run.id}/answers/list`]: (_body, query) => [
      200,
      {
        items: query.get('kept')
          ? file.contradictions.items.flatMap((it) => [it.first, it.second])
          : [file.locked_answer],
        next_after: null,
      },
    ],
  });
  await screen.findByRole('grid', { name: 'What became of the answers' });
  press('Show: Kept');
  const rows = await rowsOf('Answers of the teacher');
  expect(rows.map((row) => row[3])).toEqual([OPEN, HOSTED]);
  press('Close');
  press('Show: Teacher locked');
  await waitFor(async () =>
    expect((await rowsOf('Answers of the teacher')).map((row) => row[3])).toEqual(['nobody']),
  );
});

it('lists answers that contradict each other, with both teachers', async () => {
  show();
  await screen.findByText('1 pair of answers from two teachers may contradict each other');
  press('Show these answers');
  const [pair] = file.contradictions.items;
  expect(await screen.findByText(pair?.first.answer ?? '')).toBeTruthy();
  expect(screen.getByText(pair?.second.answer ?? '')).toBeTruthy();
  expect(screen.getByText(`${OPEN}, prompt 8`)).toBeTruthy();
  expect(screen.getByText(`${HOSTED}, prompt 48`)).toBeTruthy();
});

it('shows result and cost for each teacher and category', async () => {
  show();
  await screen.findByRole('heading', { name: '3 teachers, one by one' });
  const [motor] = await rowsOf(`Categories of ${OPEN}`);
  expect(motor?.slice(0, 5)).toEqual([
    'Sample: Motor',
    '140 of 150 (93.3%)',
    '75 of 150 (50%)',
    '125 of 150 (83.3%)',
    '40 of 40',
  ]);
  const [travel] = await rowsOf(`Categories of ${HOSTED}`);
  expect(travel?.[5]).toContain('380 tokens read, 826 written');
  const [house] = await rowsOf('Categories of Sample Unknown Terms 7B');
  expect(house?.slice(1, 3)).toEqual(['no test case', '65 of 130 (50%)']);
  expect(house?.[5]).toBe('nothing');
  expect(screen.getByText('Locked, so it did nothing')).toBeTruthy();
});

it('shows nothing of this for one teacher', async () => {
  show(oneRun({ id: run.id, step: 'report', state: 'succeeded' }), {
    [`GET /runs/${run.id}/report`]: () => [200, { ...report, teachers: [] }],
    [`GET /runs/${run.id}/answers`]: () => [200, plainAnswers()],
    [`GET /runs/${run.id}/test`]: () => [200, { ...test, teachers: [] }],
  });
  await screen.findByRole('grid', { name: 'What became of the answers' });
  expect(screen.queryByRole('grid', { name: 'Teachers' })).toBeNull();
  expect(screen.queryByText(/one by one/)).toBeNull();
  expect(screen.queryByText(/may contradict/)).toBeNull();
});

it('shows which teacher scores at which steps', async () => {
  show(
    { ...run, method: 'on_policy', state: 'running', step: 'training' },
    {
      [`GET /runs/${run.id}/scoring`]: () => [
        200,
        scoring({
          teachers: [
            {
              name: OPEN,
              categories: [],
              for_the_rest: true,
              questions: 40,
              dataset_version_id: 'one',
              first_step: 1,
              last_step: 40,
              same: 0.71,
              seconds: 600,
            },
            {
              name: 'Sample Second Open 20B',
              categories: ['Sample: Travel'],
              for_the_rest: false,
              questions: 30,
              dataset_version_id: 'two',
              first_step: null,
              last_step: null,
              same: null,
              seconds: null,
            },
          ],
        }),
      ],
      [`GET /runs/${run.id}/answers`]: () => [
        200,
        plainAnswers({ total: 70, there: 0, kept: 0, rejected: [] }),
      ],
    },
  );
  const rows = await rowsOf('Teachers, one after the other');
  expect(rows.map((row) => row.slice(1, 5))).toEqual([
    ['40', '1 to 40', '71%', '10 min'],
    ['30', 'not yet', 'no data', 'no data'],
  ]);
  expect(screen.getByText(/One teacher at a time is in the memory/)).toBeTruthy();
  expect(screen.getByRole('link', { name: `Open the questions for ${OPEN}` })).toBeTruthy();
});

it('says in words what a teacher takes', () => {
  expect(partInWords({ categories: [], for_the_rest: true })).toBe('everything else');
  expect(partInWords({ categories: ['a', 'b'], for_the_rest: false })).toBe('“a” and “b”');
  expect(partInWords({ categories: ['a', 'b', 'c'], for_the_rest: true })).toBe(
    '“a”, “b” and “c”, and everything else',
  );
});
