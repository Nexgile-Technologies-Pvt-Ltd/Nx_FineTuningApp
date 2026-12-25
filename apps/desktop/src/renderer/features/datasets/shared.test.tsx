import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { SharedCategory, SharedPlan, SharedPlanView, SharedReview, SharedTask } from './api';
import {
  type Answer,
  details,
  ID,
  one,
  open,
  playEngine,
  prepare,
  ROW,
  rowDetails,
  sent,
  version,
} from './testing';

prepare();

// Made-up data.
const people = [
  { id: 'a', name: 'Ada Sample', email: 'ada@example.com' },
  { id: 'b', name: 'Ben Sample', email: null },
  { id: 'd', name: 'Dea Sample', email: null },
];

const plan: SharedPlan = {
  categories: [{ category: 'Hail', experts: ['a', 'b'] }],
  deciders: ['d'],
  reviewers: 2,
  rows: 30,
  days: 7,
  minimum: 0.667,
};

const view: SharedPlanView = {
  plan,
  version: 1,
  created_by: 'Sample Owner',
  created_at: '2026-12-25T09:00:00Z',
  people,
};

const agreement = { rows: 30, answers: 60, same: 28, alpha: 0.84, lopsided: false };

const hail: SharedCategory = {
  category: 'Hail',
  state: 'met',
  rows: 400,
  sample: 30,
  waiting: 0,
  late: 0,
  nobody: 0,
  disputed: 0,
  agreement,
  few: false,
  started_at: '2026-12-25T09:00:00Z',
  from_version: null,
  earlier: [],
  allowed_reason: null,
  allowed_by: null,
  allowed_at: null,
};

const shared: SharedReview = {
  plan,
  categories: [hail],
  without_plan: [],
  experts: [],
  unclear: [],
  old_rubric: false,
};

const review = {
  rubric: { version: 1, points: ['Right.', 'Complete.'], created_by: 'App', created_at: null },
  sample: null,
  whole: null,
  categories: [],
  decisions: {},
  old_rubric: 0,
  edited_waiting: 0,
  edited_rejected: 0,
  seconds: null,
  hint: null,
};

const task = (row_id: string, more: Partial<SharedTask> = {}): SharedTask => ({
  row_id,
  decides: false,
  due_at: '2027-01-01T09:00:00Z',
  late: false,
  ...more,
});

function play(
  found: {
    view?: Partial<SharedPlanView>;
    shared?: Partial<SharedReview>;
    tasks?: SharedTask[];
  } = {},
  more: Record<string, Answer | (() => Answer)> = {},
) {
  return playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/review`]: [200, review],
    'GET /shared-review/plan': [200, { ...view, ...found.view }],
    'PUT /shared-review/plan': [200, view],
    [`GET /versions/${ID}/shared-review`]: [200, { ...shared, ...found.shared }],
    [`GET /versions/${ID}/shared-review/tasks`]: [200, { tasks: found.tasks ?? [], answered: 0 }],
    ...more,
  });
}

const start = () => open(`/datasets/versions/${ID}?part=review`);
const card = async () => {
  const title = await screen.findByRole('heading', { name: 'Several experts' });
  return within(title.closest('section') as HTMLElement);
};

it('says on the desktop that several experts need a team server', async () => {
  play({ view: { plan: null, version: 0, people: [] }, shared: { plan: null, categories: [] } });
  start();
  expect(await (await card()).findByText(/On a team server, several experts/)).toBeDefined();
  expect(screen.queryByRole('button', { name: 'Choose the experts' })).toBeNull();
});

it('saves who judges which category, and refuses a plan that cannot work', async () => {
  const request = play({
    view: { plan: null, version: 0 },
    shared: { plan: null, categories: [] },
  });
  start();
  fireEvent.click(await (await card()).findByRole('button', { name: 'Choose the experts' }));
  const save = screen.getByRole('button', { name: 'Save the plan' });
  fireEvent.click(save);
  expect(screen.getByRole('alert').textContent).toContain('at least one category');
  fireEvent.click(screen.getByLabelText('Ada Sample judges Hail'));
  fireEvent.click(save);
  expect(screen.getByRole('alert').textContent).toContain('who decides');
  fireEvent.click(screen.getByLabelText('Dea Sample decides when experts disagree'));
  fireEvent.click(save);
  expect(screen.getByRole('alert').textContent).toContain('Hail needs 2 experts');
  fireEvent.click(screen.getByLabelText('Ben Sample judges Hail'));
  fireEvent.change(screen.getByLabelText(/Lowest agreement/), { target: { value: '7' } });
  fireEvent.click(save);
  expect(screen.getByText('Enter a number from 0 to 1, such as 0.8.')).toBeDefined();
  expect(request.mock.calls.some(([it]) => it.method === 'PUT')).toBe(false);
  fireEvent.change(screen.getByLabelText(/Lowest agreement/), { target: { value: '0.8' } });
  fireEvent.click(save);
  await waitFor(() => expect(sent(request, 'PUT', '/shared-review/plan')).toBeDefined());
  expect(sent(request, 'PUT', '/shared-review/plan')).toEqual({
    project_id: version.project_id,
    line_id: null,
    plan: { ...plan, minimum: 0.8 },
  });
});

it('names the measure, explains it and shows how many rows it comes from', async () => {
  play({
    shared: {
      categories: [
        { ...hail, earlier: [{ ...agreement, alpha: 0.41 }] },
        { ...hail, category: null, few: true, from_version: 1 },
      ],
      without_plan: ['Storm'],
      experts: [
        { name: 'Ada Sample', open: 3, late: 1, answered: 27, due_at: '2027-01-01T09:00:00Z' },
      ],
    },
  });
  start();
  const shown = await card();
  expect(await shown.findByRole('columnheader', { name: "Krippendorff's alpha" })).toBeDefined();
  const row = within(shown.getByRole('row', { name: /Hail/ }));
  expect(row.getByText('0.84')).toBeDefined();
  expect(row.getByText(/With earlier rubrics: 0.41/)).toBeDefined();
  expect(row.getByText(/30 rows of 30/)).toBeDefined();
  expect(row.getByText('28 of 30')).toBeDefined();
  expect(row.getByText('Enough agreement')).toBeDefined();
  expect(shown.getByText(/Few rows/)).toBeDefined();
  expect(shown.getByText('Judged in version 1')).toBeDefined();
  expect(shown.getByText('What the agreement means')).toBeDefined();
  expect(shown.getByText(/as often as people who guess/)).toBeDefined();
  expect(shown.getByText(/at least 0.67/)).toBeDefined();
  expect(shown.getByText('Without experts: Storm')).toBeDefined();
  expect(shown.getByRole('cell', { name: '3, 1 late' })).toBeDefined();
});

it('says that the measure can mislead, and lets a person allow the category', async () => {
  const request = play(
    {
      shared: {
        categories: [
          {
            ...hail,
            state: 'below',
            agreement: { rows: 40, answers: 80, same: 39, alpha: -0.01, lopsided: true },
          },
        ],
      },
    },
    { [`POST /versions/${ID}/shared-review/permits`]: [204, null] },
  );
  start();
  const shown = await card();
  expect(await shown.findByText('Too little agreement')).toBeDefined();
  expect(shown.getByText(/this measure can mislead/)).toBeDefined();
  fireEvent.click(shown.getByRole('button', { name: 'Allow with a reason' }));
  fireEvent.change(screen.getByLabelText('Why is this good enough?'), {
    target: { value: '39 of 40 are equal.' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Allow the release' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/permits')).toEqual({
      category: 'Hail',
      reason: '39 of 40 are equal.',
    }),
  );
});

it('offers nothing to allow when the experts really disagree, and names the unclear points', async () => {
  play({
    shared: {
      categories: [{ ...hail, state: 'below', agreement: { ...agreement, alpha: 0.3 } }],
      unclear: [{ point: 2, text: 'Complete.', split: 9, named: 12, rows: [ROW] }],
      old_rubric: true,
    },
  });
  start();
  const shown = await card();
  expect(await shown.findByText('Too little agreement')).toBeDefined();
  expect(shown.queryByRole('button', { name: 'Allow with a reason' })).toBeNull();
  expect(shown.getByText(/Seen differently in 9 of 12 rows/)).toBeDefined();
  expect(shown.getByText(/The rubric was changed after this round/)).toBeDefined();
  expect(shown.getByRole('link', { name: 'Example 1' }).getAttribute('href')).toBe(
    `/datasets/versions/${ID}?row=${ROW}`,
  );
});

it('starts a round for the categories that need one', async () => {
  const request = play(
    {
      shared: {
        categories: [
          hail,
          { ...hail, category: 'Storm', state: 'grew', waiting: 4 },
          { ...hail, category: null, state: 'not_started', agreement: { ...agreement, rows: 0 } },
        ],
      },
    },
    { [`POST /versions/${ID}/shared-review/rounds`]: [201, { rows: 60, passed_over: 2 }] },
  );
  start();
  const shown = await card();
  fireEvent.click(await shown.findByRole('button', { name: 'Start a round' }));
  expect((screen.getByLabelText('Hail') as HTMLInputElement).checked).toBe(false);
  expect(screen.getByText(/4 answers are still missing/)).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Give the rows to the experts' }));
  expect(await screen.findByText(/60 rows are with the experts now. 2 rows were/)).toBeDefined();
  expect(sent(request, 'POST', '/rounds')).toEqual({ categories: ['Storm', null] });
});

const second = '01900000-0000-7000-8000-0000000000b2';
const shownRow = (it: SharedTask, answers: unknown[] = []) => [
  200,
  {
    task: it,
    details: { ...rowDetails, row: { ...rowDetails.row, row_id: it.row_id } },
    rubric: review.rubric,
    answers,
  },
];

it('lets an expert judge with keys, and shows no other answer', async () => {
  const first = task(ROW);
  const late = task(second, { late: true });
  const request = play(
    { tasks: [first, late] },
    {
      [`GET /versions/${ID}/shared-review/rows/${ROW}`]: shownRow(first) as Answer,
      [`GET /versions/${ID}/shared-review/rows/${second}`]: shownRow(late) as Answer,
      [`PUT /versions/${ID}/shared-review/rows/${ROW}/answer`]: [204, null],
      [`PUT /versions/${ID}/shared-review/rows/${second}/answer`]: [204, null],
    },
  );
  open(`/datasets/versions/${ID}/shared-review`);
  const region = await screen.findByRole('region', { name: 'Row to judge' });
  await waitFor(() => expect(document.activeElement).toBe(region));
  expect(screen.getByText('Row 1 of 2')).toBeDefined();
  expect(screen.queryByText('What the experts said')).toBeNull();
  expect(screen.queryByRole('button', { name: /^Edit/ })).toBeNull();
  expect(screen.queryByRole('button', { name: /^Skip/ })).toBeNull();
  // An edit is for the person who decides.
  fireEvent.keyDown(region, { key: 'e' });
  expect(screen.queryByRole('form', { name: 'Edit the row' })).toBeNull();
  fireEvent.keyDown(region, { key: 'a' });
  expect(await screen.findByText('Row 1 of 1')).toBeDefined();
  expect(sent(request, 'PUT', `${ROW}/answer`)).toMatchObject({ decision: 'accept', points: [] });

  const next = await screen.findByRole('region', { name: 'Row to judge' });
  expect(screen.getByText(/You can still answer/)).toBeDefined();
  fireEvent.keyDown(next, { key: 'r' });
  fireEvent.keyDown(screen.getByLabelText('2. Complete.'), { key: '2' });
  fireEvent.click(screen.getByRole('button', { name: 'Reject the row' }));
  expect(await screen.findByText('Nothing waits for you here')).toBeDefined();
  expect(screen.getByText(/You have judged 2 rows/)).toBeDefined();
  expect(sent(request, 'PUT', `${second}/answer`)).toMatchObject({
    decision: 'reject',
    points: [2],
  });
});

it('shows the answers without names to the person who decides', async () => {
  const mine = task(ROW, { decides: true, due_at: null });
  const request = play(
    { tasks: [mine] },
    {
      [`GET /versions/${ID}/shared-review/rows/${ROW}`]: shownRow(mine, [
        { decision: 'accept', points: [], comment: '' },
        { decision: 'reject', points: ['Complete.'], comment: 'Half is missing.' },
      ]) as Answer,
      [`PUT /versions/${ID}/shared-review/rows/${ROW}/decision`]: [200, { hint: null }],
    },
  );
  open(`/datasets/versions/${ID}/shared-review`);
  const region = await screen.findByRole('region', { name: 'Row to decide about' });
  expect(within(region).getByText('Good as it is')).toBeDefined();
  expect(within(region).getByText('Half is missing.')).toBeDefined();
  expect(within(region).getByText('Not met: Complete.')).toBeDefined();
  fireEvent.keyDown(region, { key: 'e' });
  const form = screen.getByRole('form', { name: 'Edit the row' });
  fireEvent.change(within(form).getByLabelText('Answer'), { target: { value: 'All of it.' } });
  fireEvent.change(within(form).getByLabelText(/In your words/), { target: { value: 'Whole.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the edit' }));
  await waitFor(() => expect(sent(request, 'PUT', '/decision')).toBeDefined());
  const body = sent(request, 'PUT', '/decision');
  expect(body).toMatchObject({ decision: 'edit', comment: 'Whole.' });
  expect(body.messages[1].content).toBe('All of it.');
});

it('keeps the row on the screen when an answer is refused', async () => {
  const mine = task(ROW);
  play(
    { tasks: [mine] },
    {
      [`GET /versions/${ID}/shared-review/rows/${ROW}`]: shownRow(mine) as Answer,
      [`PUT /versions/${ID}/shared-review/rows/${ROW}/answer`]: [
        404,
        {
          code: 'datasets.no_shared_task',
          detail: 'This row does not wait for you.',
          next_step: 'Go back to your list.',
        },
      ],
    },
  );
  open(`/datasets/versions/${ID}/shared-review`);
  fireEvent.keyDown(await screen.findByRole('region', { name: 'Row to judge' }), { key: 'a' });
  expect(await screen.findByText('This row does not wait for you.')).toBeDefined();
  expect(screen.getByText('Row 1 of 1')).toBeDefined();
});

it('tells on the list of datasets which rows wait', async () => {
  play(
    {},
    {
      'GET /versions': [200, one(version)],
      'GET /shared-review/mine': [
        200,
        [
          {
            version_id: ID,
            dataset_name: 'Sample questions',
            number: 2,
            open: 12,
            late: 1,
            to_decide: 3,
            due_at: '2027-01-01T09:00:00Z',
          },
        ],
      ],
    },
  );
  open(`/datasets?project=${version.project_id}`);
  const link = await screen.findByRole('link', { name: 'Sample questions, version 2' });
  expect(link.getAttribute('href')).toBe(`/datasets/versions/${ID}/shared-review`);
  expect(link.closest('li')?.textContent).toMatch(/12 rows to judge, 1 of them late, 3 rows/);
});
