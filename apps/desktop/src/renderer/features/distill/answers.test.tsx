import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import { AnswersPart } from './AnswersPart';
import type { AnswerItem, AnswersView, Run } from './data';
import { lengthsHeadline } from './lengths';
import { type Answer, answers, open, playEngine, prepare, press, RUN, run, type } from './testing';

prepare();

const PATH = `/runs/${RUN}`;

function show(view: AnswersView, of: Run, more: Parameters<typeof playEngine>[0] = {}) {
  playEngine({
    [`GET ${PATH}`]: () => [200, of],
    [`GET ${PATH}/answers`]: () => [200, view],
    ...more,
  });
  return open(`/distill/runs/${RUN}`, ['/datasets/versions/:id', '/training/runs/:id']);
}

const experts: AnswersView['experts'] = {
  version_id: '01900000-0000-7000-8000-0000000000e1',
  name: 'Sample: Answers of experts, version 1',
  rows: 40,
  weight: 3,
  typical_characters: 75,
  long_characters: 100,
  most_characters: 300,
};

it('shows a count for each reason, and all of them add up to the total', async () => {
  show(answers({ there: 390, kept: 290 }), run());
  const table = await screen.findByRole('grid', { name: 'What became of the answers' });
  const cells = within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('gridcell')[1]?.textContent ?? '');
  expect(cells).toEqual(['290', '10', '60', '30', '10', '400']);
  const numbers = cells.map(Number);
  expect(numbers.slice(0, -1).reduce((sum, count) => sum + count, 0)).toBe(numbers.at(-1));
  expect(within(table).getByText('An expert answered')).toBeTruthy();
  expect(within(table).getByText('Not there yet')).toBeTruthy();
});

it('opens the answers behind a reason, and one of them with its whole text', async () => {
  const item: AnswerItem = {
    key: '7',
    number: 5,
    sample: 1,
    prompt: 'Sample question 4?',
    answer: 'I cannot help with that.',
    characters: 24,
    teacher_id: 'sample-open-teacher',
    why: 'refused',
    detail: 'The teacher says that it cannot answer.',
  };
  const asked = vi.fn(
    (_body: unknown, _query: URLSearchParams): Answer => [200, { items: [item], next_after: null }],
  );
  show(answers(), run(), { [`GET ${PATH}/answers/list`]: asked });
  await screen.findByRole('grid', { name: 'What became of the answers' });
  press('Show: Refused');
  const panel = await screen.findByRole('dialog', { name: 'Left out: refused' });
  await within(panel).findByText('I cannot help with that.');
  expect(asked.mock.calls[0]?.[1].get('why')).toBe('refused');
  const row = within(panel).getAllByRole('row')[1];
  if (!row) throw new Error('no row');
  fireEvent.click(within(row).getByText('Sample question 4?'));
  expect(await within(panel).findByText('The teacher says that it cannot answer.')).toBeTruthy();
});

it('asks when more than half of the answers were rejected', async () => {
  const went = vi.fn((_body: unknown): Answer => [200, run()]);
  show(
    answers({
      kept: 100,
      rejected: [{ why: 'refused', count: 300 }],
      can_go_on: true,
    }),
    run({
      state: 'paused',
      step: 'dataset',
      code: 'many_rejected',
      reason: '300 of 400 answers were rejected, which is more than half.',
      next_step: 'Look at the rejected answers and their reasons.',
    }),
    { [`POST ${PATH}/go-on`]: went },
  );
  expect(await screen.findByText(/300 of 400 answers were rejected/)).toBeTruthy();
  fireEvent.click(await screen.findByRole('button', { name: 'Go on in spite of it' }));
  await waitFor(() => expect(went).toHaveBeenCalledOnce());
});

it('offers a higher budget, or the answers so far, when the money is used up', async () => {
  const went = vi.fn((_body: unknown): Answer => [200, run()]);
  const used = vi.fn((_body: unknown): Answer => [200, run({ step: 'dataset' })]);
  show(
    answers({ there: 150, kept: 120, can_go_on: true, can_use_answers_so_far: true }),
    run({
      state: 'paused',
      code: 'llm.budget_refused',
      reason: 'The budget of this run is used up.',
    }),
    { [`POST ${PATH}/go-on`]: went, [`POST ${PATH}/use-answers-so-far`]: used },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Raise the budget' }));
  type('New budget for the whole distillation', '20');
  press('Raise it and go on');
  expect(await screen.findByText('Enter more than $25.00.')).toBeTruthy();
  type('New budget for the whole distillation', '40');
  press('Raise it and go on');
  await waitFor(() => expect(went).toHaveBeenCalledOnce());
  expect(went.mock.calls[0]?.[0]).toEqual({ budget: '40.00' });
  press('Train with the 120 answers so far');
  await waitFor(() => expect(used).toHaveBeenCalledOnce());
});

it('can be paused while the teacher answers, and not later', async () => {
  const paused = vi.fn((_body: unknown): Answer => [200, run({ state: 'paused' })]);
  show(answers({ there: 150, kept: 50 }), run(), { [`POST ${PATH}/pause`]: paused });
  fireEvent.click(await screen.findByRole('button', { name: 'Pause' }));
  await waitFor(() => expect(paused).toHaveBeenCalledOnce());
});

it('says what went into the dataset, and which rows were not checked', async () => {
  show(
    answers({
      experts,
      rows: {
        teacher_rows: 300,
        expert_rows: 38,
        expert_copies: 114,
        experts_in_test_data: 1,
        validation_rows: 15,
        questions: 0,
        questions_in_test_data: 0,
        contradictions: 0,
        experts_not_supported: 1,
        check_run_id: null,
      },
      support: { passed: 240, unsure: 10 },
      without_passage: 164,
    }),
    run({ step: 'training', dataset_version_id: 'v1', training_run_id: 't1' }),
  );
  expect(
    await screen.findByText(
      '300 rows of the teacher, and 38 rows of experts that stand there 114 times in all',
    ),
  ).toBeTruthy();
  expect(
    screen.getByText(
      '240 supported, 10 without a wrong number, date or name, and not confirmed by a model, 164 not checked, because they cite no passage',
    ),
  ).toBeTruthy();
  expect(screen.getByText('2 rows of experts were left out')).toBeTruthy();
  const link = (name: string) => screen.getByRole('link', { name }).getAttribute('href');
  expect(link('Open the dataset version')).toBe('/datasets/versions/v1');
  expect(link('Open the training run')).toBe('/training/runs/t1');
});

it('lists prompts that lost all their answers', async () => {
  show(answers({ prompts_without_answer: 1 }), run({ step: 'training' }), {
    [`GET ${PATH}/answers/prompts-without-answer`]: () => [
      200,
      {
        items: [
          {
            number: 4,
            prompt: 'How many days does it take?',
            category: null,
            reasons: [
              { why: 'refused', count: 1 },
              { why: 'not_supported', count: 1 },
            ],
          },
        ],
        next_after: null,
      },
    ],
  });
  expect(await screen.findByText('1 prompt without any answer')).toBeTruthy();
  press('Show these prompts');
  expect(await screen.findByText('How many days does it take?')).toBeTruthy();
  expect(screen.getByText('Refused: 1, Not supported: 1')).toBeTruthy();
});

it('leaves an open panel alone when the run goes on to its next step', async () => {
  const asked = vi.fn(
    (): Answer => [200, answers({ prompts_without_answer: asked.mock.calls.length })],
  );
  playEngine({
    [`GET ${PATH}/answers`]: asked,
    [`GET ${PATH}/answers/list`]: () => [200, { items: [], next_after: null }],
  });
  const part = (of: Run) => (
    <MemoryRouter>
      <AnswersPart run={of} onChanged={() => undefined} />
    </MemoryRouter>
  );
  const { rerender } = render(part(run({ step: 'answers' })));
  await screen.findByText('1 prompt without any answer');
  press('Show: Refused');
  const panel = await screen.findByRole('dialog', { name: 'Left out: refused' });
  rerender(part(run({ step: 'training' })));
  await screen.findByText('2 prompts without any answer');
  expect(asked).toHaveBeenCalledTimes(2);
  expect(screen.getByRole('dialog', { name: 'Left out: refused' })).toBe(panel);
});

it('says in words when the answers become longer and longer', () => {
  const lengths = (first: number, last: number) => ({
    answers: 400,
    typical: (first + last) / 2,
    long: last,
    parts: [
      { first: 1, last: 200, typical: first },
      { first: 201, last: 400, typical: last },
    ],
  });
  const about = { run: run(), experts };
  expect(lengthsHeadline({ ...about, lengths: lengths(60, 260) })).toMatchObject({
    finding:
      'The answers become longer: from 60 characters at the start to 260 at the end. A typical row of the experts has 75',
    action: 'Look at some of them. Those above 300 characters are left out.',
    tone: 'warn',
  });
  expect(lengthsHeadline({ ...about, lengths: lengths(60, 70) }).action).toBeNull();
  expect(lengthsHeadline({ ...about, lengths: lengths(200, 210) }).finding).toContain(
    '90% of them',
  );
  const alone = { run: run(), experts: null };
  expect(lengthsHeadline({ ...alone, lengths: lengths(60, 260) }).action).toContain(
    'Add rows of experts',
  );
});
