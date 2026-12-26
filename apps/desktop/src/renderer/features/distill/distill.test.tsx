import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import choicesFile from '../../../../../../fixtures/distill/start-choices.json';
import type { Run } from './data';
import {
  type Answer,
  estimate,
  LINE,
  model,
  NEW,
  open,
  options,
  plan,
  playEngine,
  PROJECT,
  prepare,
  press,
  prompts,
  RUN,
  run,
  type,
  withPrompts,
} from './testing';
import { problemsOf, startValues, toAmount } from './values';

prepare();

async function showPlan() {
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  type('Budget', '25');
  press('Show the plan');
  await screen.findByRole('heading', { name: 'Plan' });
}

it('sends the choices of the screen, from which the engine makes the same file as for a program', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({ 'POST /plan': sent });
  open(NEW);
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  type('Budget', '25');
  type('Prompts to use (optional)', '200');
  type('Epochs', '2');
  type('Learning rate', '1e-4');
  fireEvent.click(screen.getByLabelText('4 bits (QLoRA)'));
  press('Show the plan');
  await screen.findByRole('heading', { name: 'Plan' });
  // engine/nx_engine/modules/distill/tests/test_same_file.py goes on from this file.
  expect(sent.mock.calls[0]?.[0]).toEqual(choicesFile);
});

it('needs a teacher, a student, prompts and a budget, and nothing else', async () => {
  const started = vi.fn((_body: unknown): Answer => [201, run()]);
  playEngine({
    'POST /plan': () => [200, plan()],
    'POST /runs': started,
    [`GET /runs/${RUN}`]: () => [200, run()],
  });
  const router = open(NEW);
  await showPlan();
  const table = screen.getByRole('grid', { name: 'Estimate' });
  // The test costs money too, and the sum has it.
  expect(within(table).getByText(/^Answers 200 cases of the test set/)).toBeTruthy();
  expect(within(table).getByText('$0.26 to $2.05')).toBeTruthy();
  expect(within(table).getByText('$1.78 to $8.15')).toBeTruthy();
  press('Start the distillation');
  await screen.findByRole('heading', { name: 'Sample distillation' });
  expect(router.state.location.pathname).toBe(`/distill/runs/${RUN}`);
  expect(started.mock.calls[0]?.[0]).toMatchObject({ confirmed: 'sha256:one' });
});

it('mixes in rows of experts, with a weight and a limit for the length', async () => {
  const sent = vi.fn((_body: unknown): Answer => {
    const experts = {
      version_id: 'v1',
      name: 'Sample: Answers of experts, version 1',
      rows: 40,
      weight: 3,
      typical_characters: 75,
      long_characters: 100,
      most_characters: 200,
    };
    return [200, plan({ experts })];
  });
  const datasets = [{ version_id: 'v1', name: 'Sample: Answers of experts, version 1', rows: 40 }];
  playEngine({
    'GET /options': () => [200, { ...withPrompts, datasets }],
    'POST /plan': sent,
  });
  open(NEW);
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  expect(screen.queryByLabelText('Weight of an expert row')).toBeNull();
  type('Rows of experts (optional)', 'v1');
  type('Weight of an expert row', '3');
  type('Longest answer against the experts (optional)', '2');
  await showPlan();
  expect(sent.mock.calls[0]?.[0]).toMatchObject({
    expert_version_id: 'v1',
    every_expert_row: false,
    expert_weight: 3,
    longer_than_experts: 2,
  });
  expect(screen.getByText(/each of them counts 3 times/).textContent).toContain(
    'more than 200 characters are left out',
  );
});

it('says which field is missing, in words', () => {
  const values = startValues({ ...options, default_teacher_id: null });
  expect(Object.keys(problemsOf(values, [])).sort()).toEqual(['budget', 'prompts', 'teacher']);
  const wrong = { ...startValues(withPrompts), budget: '5', sample: '401', answers: '9' };
  expect(problemsOf(wrong, [prompts])).toEqual({
    sample: 'Enter a whole number from 1 to 400, or leave it empty for all.',
    answers: 'Enter a whole number from 1 to 8.',
  });
  const heavy = { ...startValues(withPrompts), budget: '5', expert_weight: '1.5' };
  expect(problemsOf(heavy, [prompts]).expert_weight).toContain('from 1 to 20');
  const same = { ...startValues(withPrompts), budget: '5', answers: '3', temperature: '0' };
  expect(problemsOf(same, [prompts]).temperature).toContain('more than 0');
});

it('reads an amount as people write it', () => {
  expect(['25', '25.5', '0.10', '0', '-1', '', 'ten', '0.001'].map(toAmount)).toEqual([
    '25.00',
    '25.50',
    '0.10',
    null,
    null,
    null,
    null,
    null,
  ]);
});

it('shows a locked teacher with the reason, and does not let anybody choose it', async () => {
  playEngine({});
  open(NEW);
  const teachers = await screen.findByRole('group', { name: 'Teacher' });
  const locked = within(teachers).getByLabelText<HTMLInputElement>('Sample Locked Teacher');
  expect(locked.disabled).toBe(true);
  expect(within(teachers).getByText(/limit training on its output/)).toBeTruthy();
  const free = within(teachers).getByLabelText<HTMLInputElement>('Sample Open Teacher 30B');
  expect(free.checked).toBe(true);
  expect(within(teachers).getAllByText('Runs here').length).toBeGreaterThan(0);
  expect(
    within(teachers).getAllByText(/Sample-Permissive-1.0, 30B parameters/).length,
  ).toBeGreaterThan(0);
});

it('offers both ways when training is there', async () => {
  playEngine({});
  open(NEW, ['/training/new']);
  const ways = await screen.findByRole('navigation', { name: 'What the model learns from' });
  const tune = within(ways).getByRole('link', { name: /Tune on my answers/ });
  expect(tune.getAttribute('href')).toBe(`/training/new?project=${PROJECT}&line=${LINE}`);
  expect(
    within(ways)
      .getByRole('link', { name: /Learn from a teacher/ })
      .getAttribute('aria-current'),
  ).toBe('page');
});

const TOO_SMALL = {
  code: 'distill.budget_covers_part',
  detail: 'Sample: the budget covers 97 of 400 prompts and the training.',
  next_step: 'Choose a sample or a higher budget.',
};

it('turns the offers for a budget that is too small into a new plan', async () => {
  const sent = vi.fn((body: unknown): Answer => {
    const { use_prompts, budget, accept_part } = body as {
      use_prompts: number | null;
      budget: { amount: string };
      accept_part: boolean;
    };
    if (use_prompts === 97 || budget.amount === '6.11' || accept_part) return [200, plan()];
    return [
      200,
      plan({
        can_start: false,
        can_accept_part: true,
        problems: [TOO_SMALL],
        estimate: {
          ...estimate,
          budget: { ...estimate.budget, covers_all: false, covers_prompts: 97, needed: '6.11' },
        },
      }),
    ];
  });
  playEngine({ 'POST /plan': sent });
  open(NEW);
  await showPlan();
  expect(screen.getByText(TOO_SMALL.detail)).toBeTruthy();
  expect(screen.getByText('The plan says what is in the way.')).toBeTruthy();
  const budget = screen.getByLabelText<HTMLInputElement>('Budget');

  press('Start, and ask me when it is used up');
  await waitFor(() => expect(screen.queryByText(TOO_SMALL.detail)).toBeNull());
  expect(sent.mock.calls.at(-1)?.[0]).toMatchObject({ accept_part: true, use_prompts: null });

  // Another choice, and the question comes again.
  type('Budget', '4');
  expect(screen.getByText(/You changed something/)).toBeTruthy();
  press('Show the new plan');
  await screen.findByText(TOO_SMALL.detail);
  expect(sent.mock.calls.at(-1)?.[0]).toMatchObject({ accept_part: false });

  press('Raise the budget to $6.11');
  await waitFor(() => expect(screen.queryByText(TOO_SMALL.detail)).toBeNull());
  expect(budget.value).toBe('6.11');

  type('Budget', '4');
  press('Show the new plan');
  await screen.findByText(TOO_SMALL.detail);
  press('Use a sample of 97');
  await waitFor(() => expect(screen.queryByText(TOO_SMALL.detail)).toBeNull());
  expect(screen.getByLabelText<HTMLInputElement>('Prompts to use (optional)').value).toBe('97');
});

it('shows a teacher that is paid by the hour without a made-up sum', async () => {
  const nobody = { low_micros: null, high_micros: null, currency: null };
  const hour = 'Sample: 4.00 USD for an hour of sample-gpu.';
  playEngine({
    'POST /plan': () => [
      200,
      plan({
        estimate: {
          ...estimate,
          teacher: { ...estimate.teacher, by_the_hour: true, cost: { ...nobody, basis: hour } },
          total: { ...nobody, basis: 'Sample: the sum is not known before.' },
          budget: { ...estimate.budget, covers_all: null, covers_prompts: null },
        },
      }),
    ],
  });
  open(NEW);
  await showPlan();
  const table = within(screen.getByRole('grid', { name: 'Estimate' }));
  expect(table.getByText('by the hour')).toBeTruthy();
  expect(table.getByText(hour)).toBeTruthy();
  expect(
    screen.getByText(
      'the training, and as many hours of the teacher as the rest pays for. The test is not part of it',
    ),
  ).toBeTruthy();
});

it('offers a server or another teacher when the teacher does not fit', async () => {
  const other = {
    ...model('sample-locked-teacher'),
    blocked_reason: null,
    place: 'this_computer' as const,
    files_here: false,
  };
  const sent = vi.fn((body: unknown): Answer => {
    const { teacher_id } = body as { teacher_id: string };
    if (teacher_id === other.id) return [200, plan({ teacher: other })];
    return [
      200,
      plan({
        can_start: false,
        problems: [
          {
            code: 'distill.teacher_does_not_fit',
            detail: 'Sample: it does not fit on this computer.',
            next_step: 'Run it on a GPU server.',
          },
        ],
        alternatives: [other],
      }),
    ];
  });
  playEngine({
    'POST /plan': sent,
    'GET /options': () => [
      200,
      {
        ...withPrompts,
        teachers: withPrompts.teachers.map((it) => (it.id === other.id ? other : it)),
      },
    ],
  });
  open(NEW, ['/catalogue/connections']);
  await showPlan();
  expect(screen.getByRole('link', { name: /Add a GPU server/ }).getAttribute('href')).toBe(
    '/catalogue/connections',
  );
  const others = within(screen.getByRole('region', { name: 'Other teachers' }));
  expect(others.getByText(/Has to be downloaded first/)).toBeTruthy();
  press('Use Sample Locked Teacher');
  await waitFor(() => expect(screen.queryByText(/does not fit on this computer/)).toBeNull());
  expect(sent.mock.calls.at(-1)?.[0]).toMatchObject({ teacher_id: other.id });
});

it('shows every warning, and starts in spite of an estimate only with a reason', async () => {
  const sent = vi.fn((body: unknown): Answer => {
    const { override_reason } = body as { override_reason: string | null };
    const warnings = ['99 prompts are few.', 'The student is as large as the teacher.'];
    if (override_reason) return [200, plan({ warnings })];
    return [
      200,
      plan({
        warnings,
        can_start: false,
        can_override: true,
        problems: [
          { code: 'compute.does_not_fit', detail: 'Sample: too large.', next_step: 'Use 4 bits.' },
        ],
      }),
    ];
  });
  playEngine({ 'POST /plan': sent });
  open(NEW);
  await showPlan();
  expect(screen.getByText('99 prompts are few.')).toBeTruthy();
  expect(screen.getByText('The student is as large as the teacher.')).toBeTruthy();
  press('Start it anyway');
  type('Reason', 'I know this GPU.');
  press('Add to the plan');
  await screen.findByText('Starts in spite of the estimate');
  expect(sent.mock.calls.at(-1)?.[0]).toMatchObject({ override_reason: 'I know this GPU.' });
});

it('adds prompts from a file and says what was left out', async () => {
  const added = vi.fn((_body: unknown): Answer => [201, prompts]);
  playEngine({ 'GET /options': () => [200, options], 'POST /prompt-sets/from-file': added });
  open(NEW);
  fireEvent.click(await screen.findByRole('button', { name: 'Add prompts' }));
  const dialog = await screen.findByRole('dialog', { name: 'Add prompts' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add prompts' }));
  expect(await within(dialog).findByText('Choose a file.')).toBeTruthy();
  const input = dialog.querySelector('input[type="file"]');
  if (!input) throw new Error('no field for the file');
  const file = new File(['Grüße?\nTwo?'], 'Sample questions.txt');
  fireEvent.change(input, { target: { files: [file] } });
  await within(dialog).findByText('“Sample questions.txt” is chosen.');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add prompts' }));
  await screen.findByText('400 prompts. 15 left out: 12 repeated, 3 in the test data.');
  expect(added.mock.calls[0]?.[0]).toEqual({
    line_id: LINE,
    name: 'Sample questions',
    file_name: 'Sample questions.txt',
    content_base64: 'R3LDvMOfZT8KVHdvPw==',
  });
});

it('adds prompts from a dataset version or from passages', async () => {
  const dataset = vi.fn((_body: unknown): Answer => [201, prompts]);
  const passages = vi.fn((_body: unknown): Answer => [201, { ...prompts, id: RUN }]);
  playEngine({
    'POST /prompt-sets/from-dataset': dataset,
    'POST /prompt-sets/from-passages': passages,
  });
  open(NEW);
  fireEvent.click(await screen.findByRole('button', { name: 'Add prompts' }));
  let dialog = await screen.findByRole('dialog', { name: 'Add prompts' });
  fireEvent.click(within(dialog).getByLabelText('The questions of a dataset'));
  const version = options.datasets[0]?.version_id ?? '';
  fireEvent.change(within(dialog).getByLabelText('Dataset version'), {
    target: { value: version },
  });
  type('Name of these prompts', 'From a dataset');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add prompts' }));
  await waitFor(() => expect(dataset).toHaveBeenCalled());
  expect(dataset.mock.calls[0]?.[0]).toMatchObject({ version_id: version });

  fireEvent.click(await screen.findByRole('button', { name: 'Add prompts' }));
  dialog = await screen.findByRole('dialog', { name: 'Add prompts' });
  fireEvent.click(within(dialog).getByLabelText('The passages of your documents'));
  expect(within(dialog).getByText(/6 passages are chosen now/)).toBeTruthy();
  fireEvent.click(within(dialog).getByLabelText('Sample: Motor (3)'));
  expect(within(dialog).getByText(/3 passages are chosen now/)).toBeTruthy();
  type('What the teacher does with each passage', 'Sum up {passage}');
  type('Name of these prompts', 'From passages');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add prompts' }));
  await waitFor(() => expect(passages).toHaveBeenCalled());
  expect(passages.mock.calls[0]?.[0]).toMatchObject({
    instruction: 'Sum up {passage}',
    category_ids: ['sample-motor'],
  });
});

it('lists the distillations, and offers the first step when there are none', async () => {
  playEngine({ 'GET /runs': () => [200, []] });
  const router = open(`/distill?project=${PROJECT}&line=${LINE}`);
  await screen.findByText('No distillations yet');
  press('Start a distillation');
  await screen.findByRole('heading', { name: 'New training' });
  expect(router.state.location.pathname).toBe('/distill/new');
  cleanup();

  playEngine({
    'GET /runs': () => [200, [run({ state: 'paused', reason: 'Sample: the money is used up.' })]],
  });
  open(`/distill?project=${PROJECT}&line=${LINE}`);
  const table = await screen.findByRole('grid', { name: 'Distillations' });
  expect(within(table).getByText('Ask the teacher')).toBeTruthy();
  expect(within(table).getByText('Sample: the money is used up.')).toBeTruthy();
});

it('shows the step of a run, and cancels it only after a question', async () => {
  let state: Run = run();
  const cancelled = vi.fn((): Answer => {
    state = run({ state: 'cancelled', reason: 'Somebody cancelled it.' });
    return [200, state];
  });
  playEngine({
    [`GET /runs/${RUN}`]: () => [200, state],
    [`GET /runs/${RUN}/file`]: () => [200, 'schema: nx.run/v1\n'],
    [`POST /runs/${RUN}/cancel`]: cancelled,
  });
  open(`/distill/runs/${RUN}`);
  await screen.findByRole('heading', { name: 'Sample distillation' });
  const now = document.querySelector('[aria-current="step"]');
  expect(now?.textContent).toContain('Ask the teacher');
  press('Show the run file');
  expect(await screen.findByText(/nx.run\/v1/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  press('Cancel');
  expect(cancelled).not.toHaveBeenCalled();
  press('Cancel the distillation');
  await screen.findByText('Somebody cancelled it.');
  expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
});
