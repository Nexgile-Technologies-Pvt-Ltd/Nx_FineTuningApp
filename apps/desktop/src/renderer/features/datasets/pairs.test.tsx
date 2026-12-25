import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { PreferenceReport, Row, WorsePreview } from './api';
import {
  details,
  ID,
  one,
  open,
  playEngine,
  prepare,
  ROW,
  row,
  rowDetails,
  teacher,
  version,
} from './testing';

prepare();

const OTHER = `${ID.slice(0, -1)}7`;
const other = { ...version, id: OTHER, dataset_name: 'Reviewed answers', number: 4 };
const said = (content: string) => [{ role: 'assistant', content, learn: true }];

const pair: Row = {
  ...row,
  kind: 'preference',
  messages: [{ role: 'user', content: 'How long do I have?', learn: true }],
  chosen: said('Ten days.'),
  rejected: said('Two days.'),
  preference: {
    reason: 'The rule says ten days.',
    mistake: 'wrong_fact',
    harmful: true,
    rejected_teacher: 'sample-writer',
  },
};

const preview: WorsePreview = {
  answers: [
    {
      row_id: ROW,
      messages: [...pair.messages, ...pair.chosen],
      worse: [{ answer: 'Two days.', reason: 'The rule says ten.', mistake: 'wrong_fact' }],
      failure: null,
    },
    { row_id: `${ROW}2`, messages: row.messages, worse: [], failure: null },
  ],
  estimate: {
    steps: 12,
    rows: 11,
    input_tokens: 9000,
    output_tokens: 2000,
    cost_micros: 1_250_000,
    currency: 'USD',
    seconds: 95,
  },
  warnings: ['The terms of this teacher were read long ago.'],
};

const basics = {
  [`GET /versions/${ID}`]: [200, details] as [number, unknown],
  [`GET /versions/${ID}/rows`]: [200, one(row)] as [number, unknown],
  [`GET /versions/${ID}/passages`]: [200, []] as [number, unknown],
  [`GET /versions/${ID}/runs`]: [200, []] as [number, unknown],
  'GET /versions': [200, { items: [version, other], next_cursor: null }] as [number, unknown],
};

const sentTo = (request: ReturnType<typeof playEngine>, end: string) => {
  const call = request.mock.calls.findLast(
    ([it]) => it.method !== 'GET' && it.path.endsWith(end),
  )?.[0];
  return call && JSON.parse(String(call.body));
};

const START = 'Write worse answers for 12 questions';

/** Chooses a teacher and tries five answers. `answer` is what the engine says to the start. */
async function tryFive(answer: [number, unknown]) {
  const request = playEngine({
    ...teacher(true),
    ...basics,
    [`POST /versions/${ID}/worse-answers/preview`]: [200, preview],
    [`POST /versions/${ID}/worse-answers`]: answer,
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Make rows' }));
  fireEvent.click(screen.getByLabelText('Pairs of a better and a worse answer'));
  await screen.findByRole('option', { name: '“Reviewed answers” version 4' });
  fireEvent.change(screen.getByLabelText('Take the good answers from'), {
    target: { value: OTHER },
  });
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  fireEvent.change(screen.getByLabelText('Teacher'), {
    target: { value: 'sample-teacher' },
  });
  await screen.findByText('The licence allows it.');
  expect(screen.getByText('Try five answers first, to see the cost.')).toBeDefined();
  fireEvent.click(screen.getByLabelText('A rule is applied in the wrong way'));
  fireEvent.click(screen.getByRole('button', { name: 'Try five answers' }));
  await screen.findByRole('region', { name: 'Preview of the worse answers' });
  return request;
}

it('shows worse answers and their cost before it writes them for all', async () => {
  const request = await tryFive([201, {}]);
  const shown = within(screen.getByRole('region', { name: 'Preview of the worse answers' }));
  expect(shown.getByText('Two days.')).toBeDefined();
  expect(shown.getByText(/The rule says ten\./)).toBeDefined();
  expect(shown.getByText(/None of the chosen mistakes fits/)).toBeDefined();
  expect(shown.getByText('$1.25')).toBeDefined();
  expect(shown.getByText('The terms of this teacher were read long ago.')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: START }));
  await waitFor(() => expect(sentTo(request, '/worse-answers')).toBeDefined());
  expect(sentTo(request, '/worse-answers')).toEqual({
    model_id: 'sample-teacher',
    source_version_id: OTHER,
    mistakes: ['missing_step', 'wrong_fact'],
    per_prompt: 1,
    skip_used: true,
  });
});

it('leads to the decision when a person has to say yes to the teacher first', async () => {
  await tryFive([
    409,
    { code: 'registry.gate_open', title: 'Not yet', detail: 'Wait.', next_step: 'Decide.' },
  ]);
  fireEvent.click(screen.getByRole('button', { name: START }));
  await screen.findByText('This model needs a decision first');
  const link = screen.getByRole('link', { name: 'Open “Decisions”' });
  expect(link.getAttribute('href')).toBe('/registry/gates');
});

it('turns the edits of reviewers into pairs, and says what it left out', async () => {
  const request = playEngine({
    ...teacher(true),
    ...basics,
    [`POST /versions/${ID}/edits-as-pairs`]: [
      200,
      { added: 3, other_question: 1, already_there: 0 },
    ],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Make rows' }));
  fireEvent.click(screen.getByLabelText('Pairs of a better and a worse answer'));
  fireEvent.click(await screen.findByLabelText('What reviewers changed'));
  fireEvent.click(screen.getByRole('button', { name: 'Turn edits into pairs' }));
  await screen.findByText(/3 pairs were added\. 1 edit also changed the question/);
  expect(sentTo(request, '/edits-as-pairs')).toEqual({ source_version_id: ID });
});

const report: PreferenceReport = {
  pairs: 8,
  to_train: 6,
  alike: 1,
  chosen_length: 125,
  rejected_length: 100,
  longer: 0.25,
  chosen_by: { person: 5, teacher: 3 },
  mistakes: { wrong_fact: 4 },
  harmful: 1,
  without_reason: 0,
  not_judged: 2,
  over_limit: 7,
  most_per_prompt: 3,
  warnings: ['The better answers are 25% longer than the worse ones on average.'],
  problem: 'Only 6 pairs are there to train on.',
  next_step: 'Add more pairs.',
};

it('says what a model could learn from the pairs, and what stops the training', async () => {
  playEngine({
    ...teacher(true),
    ...basics,
    [`GET /versions/${ID}`]: [
      200,
      { ...details, version: { ...version, kinds: ['chat', 'preference'] } },
    ],
    [`GET /versions/${ID}/support`]: [
      200,
      {
        results: {},
        waiting: 0,
        without_passage: 2,
        only_for_judge: 2,
        rejected: 0,
        accuracy: {
          right: 0,
          wrong: 0,
          unsure: 0,
          passed_without_support: 0,
          failed_with_support: 0,
        },
      },
    ],
    [`GET /versions/${ID}/preferences`]: [200, report],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Checks' }));
  await screen.findByText('Only 6 pairs are there to train on.');
  expect(screen.getByText(/Only pairs without a passage are left/)).toBeDefined();
  expect(screen.getByText(/Add more pairs\. Until then, no training run starts/)).toBeDefined();
  expect(screen.getByText(/25% longer than the worse ones/)).toBeDefined();
  const value = (label: string) => screen.getByText(label).nextSibling?.textContent;
  expect(value('Average length, better answers')).toBe('125 characters');
  expect(value('Difference in length')).toMatch(/^The better ones are 25\s?% longer$/);
  expect(value('Better answer written by a person')).toBe('5');
  expect(value('Better answer written by a model')).toBe('3');
  expect(value('Left out, because a question has at most 3 pairs')).toBe('7');
});

it('shows why one answer is better, and keeps a new reason', async () => {
  const request = playEngine({
    ...basics,
    [`GET /versions/${ID}/rows`]: [200, one(pair)],
    [`GET /versions/${ID}/rows/${ROW}`]: [200, { ...rowDetails, row: pair }],
    [`PATCH /versions/${ID}/rows/${ROW}`]: [200, { ...rowDetails, row: pair }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByText('How long do I have?'));
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  await panel.findByText('The rule says ten days.');
  expect(panel.getByText('A fact is wrong, such as an amount or a name')).toBeDefined();
  expect(panel.getByText('sample-writer')).toBeDefined();
  expect(panel.getByText('Harmful content in the worse answer')).toBeDefined();
  fireEvent.click(panel.getByRole('button', { name: 'Edit row' }));
  fireEvent.change(panel.getByLabelText('Why is the better answer better?'), {
    target: { value: 'It names the right time.' },
  });
  fireEvent.click(panel.getByLabelText('The worse answer has harmful content'));
  fireEvent.click(panel.getByRole('button', { name: 'Save row' }));
  await waitFor(() => expect(sentTo(request, ROW)).toBeDefined());
  expect(sentTo(request, ROW)).toMatchObject({
    reason: 'It names the right time.',
    harmful: false,
    rejected: [{ content: 'Two days.' }],
  });
});

it('adds a pair by hand only with a reason', async () => {
  const request = playEngine({ ...basics, [`POST /versions/${ID}/rows`]: [201, rowDetails] });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Add row' }));
  const form = within(await screen.findByRole('dialog'));
  fireEvent.click(form.getByLabelText('Add a worse answer too, for preference tuning'));
  for (const [label, value] of [
    ['Question', 'How long?'],
    ['Better answer', 'Ten days.'],
    ['Worse answer', 'Two days.'],
  ] as const) {
    fireEvent.change(form.getByLabelText(label), { target: { value } });
  }
  fireEvent.click(form.getByRole('button', { name: 'Add row' }));
  await form.findByText('Say why the better answer is better.');
  fireEvent.change(form.getByLabelText('Why is the better answer better?'), {
    target: { value: 'It is right.' },
  });
  fireEvent.click(form.getByRole('button', { name: 'Add row' }));
  await waitFor(() => expect(sentTo(request, '/rows')).toBeDefined());
  expect(sentTo(request, '/rows')).toMatchObject({
    messages: [{ role: 'user', content: 'How long?' }],
    chosen: [{ content: 'Ten days.' }],
    rejected: [{ content: 'Two days.' }],
    reason: 'It is right.',
    harmful: false,
  });
});

it('says before a run whether the teacher needs a connection', async () => {
  const answers = {
    ...teacher(true),
    ...basics,
    [`GET /versions/${ID}/passages`]: [
      200,
      [{ category_id: null, name: null, passages: 3, without_rows: 3 }],
    ] as [number, unknown],
  };
  playEngine(answers);
  open(`/datasets/versions/${ID}?part=make`);
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  const choose = (value: string) =>
    fireEvent.change(screen.getByLabelText('Teacher'), { target: { value } });
  choose('sample-teacher');
  expect(await screen.findByText(/^Works without a connection\./)).toBeDefined();

  answers['GET /model-place'] = [
    200,
    { needs: 'connection', detail: 'The connection “Sample” answers.', next_step: '' },
  ];
  cleanup();
  open(`/datasets/versions/${ID}?part=make`);
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  choose('sample-teacher');
  expect(await screen.findByText('Needs a connection')).toBeDefined();
  expect(screen.getByText('The connection “Sample” answers.')).toBeDefined();

  answers['GET /model-place'] = [
    200,
    { needs: 'pack', detail: 'The add-on pack is not installed.', next_step: 'Open Compute.' },
  ];
  cleanup();
  open(`/datasets/versions/${ID}?part=make`);
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  choose('sample-teacher');
  expect(await screen.findByText(/^The model server has to be installed first\./)).toBeDefined();
  expect(screen.getByText('The add-on pack is not installed. Open Compute.')).toBeDefined();
});
