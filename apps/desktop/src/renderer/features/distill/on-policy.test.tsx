/** The second method: the student writes, and the teacher scores each word (E13.5, #117). */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { Options, Run, Scoring } from './data';
import { followsHeadline } from './follows';
import {
  type Answer,
  type Answers,
  answers,
  model,
  NEW,
  open,
  plan,
  playEngine,
  prepare,
  press,
  RUN,
  run,
  scoring,
  type,
  withPrompts,
} from './testing';
import { problemsOf, startValues } from './values';

prepare();

const SCORES = 'It scores the answers of the student (on-policy)';
const hosted = {
  ...model('sample-locked-teacher'),
  id: 'sample-hosted',
  name: 'Sample hosted',
  blocked_reason: null,
};
const withHosted: Options = { ...withPrompts, teachers: [hosted, ...withPrompts.teachers] };
const plain = answers({ total: 400, there: 0, kept: 0, rejected: [] });
const training = (values: Partial<Run> = {}) =>
  run({ method: 'on_policy', step: 'training', training_run_id: 't1', ...values });

async function start(more: Answers = {}, options: Options = withHosted) {
  playEngine({ 'GET /options': () => [200, options], ...more });
  open(NEW);
  await screen.findByRole('heading', { name: 'Learn from a teacher' });
  type('Budget', '25');
}

function show(found: Scoring | null, state: Run = training(), more: Answers = {}) {
  playEngine({
    [`GET /runs/${RUN}`]: () => [200, state],
    [`GET /runs/${RUN}/scoring`]: () => [200, found],
    [`GET /runs/${RUN}/answers`]: () => [200, plain],
    ...more,
  });
  open(`/distill/runs/${RUN}`, ['/training/runs/:id', '/projects/lines/:id']);
}

it('sends only what belongs to a teacher that scores', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, plan()]);
  await start({ 'POST /plan': sent });
  fireEvent.click(screen.getByLabelText('Learn the reasoning steps too'));
  type('Answers for each prompt', '3');
  fireEvent.click(screen.getByLabelText(SCORES));
  for (const gone of [
    'Answers for each prompt',
    'Rows of experts (optional)',
    'Longest answer against the experts (optional)',
  ])
    expect(screen.queryByLabelText(gone)).toBeNull();
  expect(screen.queryByLabelText('Learn the reasoning steps too')).toBeNull();
  type('What the student learns', 'forward_kl');
  type('Weights of the teacher', '4');
  press('Show the plan');
  await screen.findByRole('heading', { name: 'Plan' });
  expect(sent.mock.calls[0]?.[0]).toMatchObject({
    method: 'on_policy',
    on_policy: { divergence: 'forward_kl', teacher_bits: 4 },
    answers_per_prompt: 1,
    temperature: null,
    keep_reasoning: false,
    show_passages: false,
    expert_version_id: null,
    judge_id: null,
    longer_than_experts: null,
  });
  expect(screen.getByText(/scores each word\./)).toBeTruthy();
  const row = within(screen.getByRole('grid', { name: 'Estimate' }))
    .getByText('Scores each word that the student writes')
    .closest('[role="row"]') as HTMLElement;
  expect(within(row).getAllByText('in the training')).toHaveLength(2);
});

it('does not offer a hosted model, which gives no scores', async () => {
  await start();
  fireEvent.click(screen.getByLabelText('Sample hosted'));
  fireEvent.click(screen.getByLabelText(SCORES));
  expect(screen.queryByLabelText('Sample hosted')).toBeNull();
  expect(screen.getByText(/Hosted models are not listed/)).toBeTruthy();
  press('Show the plan');
  expect(await screen.findByText('Choose the model that scores the answers.')).toBeTruthy();
});

it('is not there when the trainer does not know it', async () => {
  await start({}, { ...withHosted, can_be_on_policy: false });
  expect(screen.queryByLabelText(SCORES)).toBeNull();
});

it('offers written answers when both models have other words', async () => {
  const sent = vi.fn((body: unknown): Answer => {
    if ((body as { method: string }).method === 'written_answers') return [200, plan()];
    const problem = {
      code: 'distill.other_vocabulary',
      detail: 'Sample: 12 of 40 words have another number.',
      next_step: 'Let the teacher write the answers.',
    };
    return [200, plan({ can_start: false, can_write_answers: true, problems: [problem] })];
  });
  await start({ 'POST /plan': sent });
  fireEvent.click(screen.getByLabelText(SCORES));
  press('Show the plan');
  expect(await screen.findByText('Sample: 12 of 40 words have another number.')).toBeTruthy();
  expect(screen.getByText(/only when both split a text in the same way/)).toBeTruthy();
  expect(screen.getByRole('region', { name: 'Other teachers' })).toBeTruthy();
  press('Learn from written answers');
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByText(/12 of 40 words/)).toBeNull());
  expect((screen.getByLabelText('It writes the answers') as HTMLInputElement).checked).toBe(true);
});

it('says which number does not go together', () => {
  const values = { ...startValues(withPrompts), method: 'on_policy' as const, budget: '5' };
  const problems = (more: object) => problemsOf({ ...values, ...more }, withPrompts.prompt_sets);
  expect(problems({ answers: '99', expert_weight: '0', longer_than_experts: 'x' })).toEqual({});
  expect(problems({ temperature: '0' }).temperature).toContain('above 0');
  expect(problems({ longest_answer: '2048' }).longest_answer).toContain('less than the longest');
});

it('shows live how the student follows its teacher, and who used the GPU', async () => {
  show(scoring());
  expect(
    await screen.findByText(/The student comes closer to its teacher: the same next word for 54%/),
  ).toBeTruthy();
  expect(screen.getByText('40 of 60')).toBeTruthy();
  expect(screen.getByText(/At step 40, 3% of the answers ended in a loop/)).toBeTruthy();
  const table = within(
    screen.getByRole('grid', { name: 'GPU time of the teacher and the student' }),
  );
  expect(table.getByText('10 min')).toBeTruthy();
  expect(table.getByText('30 min')).toBeTruthy();
  expect(table.getByText('25%')).toBeTruthy();
  expect(table.getByText('So far')).toBeTruthy();
  expect(screen.queryByText('Ask the teacher')).toBeNull();
  expect(screen.getByRole('link', { name: 'Open the training run' })).toBeTruthy();
});

it('says that the student fell into loops, and which one was kept', async () => {
  const stopped = { training_state: 'succeeded', stopped_in_loops: true } as const;
  show(scoring({ ...stopped, result_step: 20 }), training({ step: 'report', version_id: 'v1' }), {
    [`GET /runs/${RUN}/report`]: () => [404, {}],
  });
  expect(await screen.findByText(/ended early, because the student fell into loops/)).toBeTruthy();
  expect(screen.getByText(/The student of step 20, from before that, was kept/)).toBeTruthy();
  const link = screen.getByRole('link', { name: 'See where the student follows its teacher' });
  expect(link.getAttribute('href')).toContain(`view=compare&distil=${RUN}`);
});

it('waits for the first step without a number', async () => {
  show(null, training({ step: 'dataset', training_run_id: null }));
  expect(await screen.findByText('The student has not started to write yet.')).toBeTruthy();
});

it('counts the time on a processor as working time', async () => {
  const time = { teacher_seconds: 60, student_seconds: 60, gpus: 0, is_final: true };
  show(scoring({ time }));
  expect(await screen.findByRole('grid', { name: 'Time of both models' })).toBeTruthy();
  expect(screen.getByText(/runs on the processor, without a GPU/)).toBeTruthy();
});

it('puts the part of the teacher into the costs', async () => {
  const spent = (entries: number, micros: string) => ({
    input_tokens: '0',
    output_tokens: '0',
    gpu_seconds: '600',
    amounts: [{ micros, currency: 'USD' }],
    entries,
    open_entries: 0,
    estimated_entries: 0,
  });
  show(scoring(), training({ state: 'succeeded', step: 'report' }), {
    [`GET /runs/${RUN}/report`]: () => [
      200,
      {
        report: null,
        repair: null,
        general: null,
        can_repair: false,
        repairs: [],
        teachers: [],
        teacher_cost: {
          answers: { ...spent(0, '0'), amounts: [] },
          scoring: spent(1, '500000'),
          test: spent(1, '100000'),
          total: [{ micros: '600000', currency: 'USD' }],
          open_entries: 0,
          hosting: 'Sample: on the same GPU.',
        },
        can_do_without_ordinary: false,
      },
    ],
  });
  const row = (await screen.findByText('Scoring the student in the training')).closest(
    '[role="row"]',
  ) as HTMLElement;
  expect(within(row).getByText('$0.50')).toBeTruthy();
  expect(screen.queryByText('Writing the training data')).toBeNull();
  expect(screen.getByText(/the rest of the training are not part of these numbers/)).toBeTruthy();
});

it('judges the student by the checks, because each step has other prompts', () => {
  const checks = [
    { step: 0, same: 0.6, repeats: 0 },
    { step: 20, same: 0.5, repeats: 0 },
  ];
  const worse = followsHeadline({ run: training(), scoring: scoring({ checks }) });
  expect(worse.finding).toContain('moves away from its teacher');
  expect(worse.tone).toBe('warn');
  const none = followsHeadline({ run: training(), scoring: scoring({ checks: [], steps: [] }) });
  expect(none.finding).toBe('There are no scores yet');
});
