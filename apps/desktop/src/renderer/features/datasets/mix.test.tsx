import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { Mix, MixCategory, Preview, RefusalPreview, Row } from './api';
import {
  type Answer,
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

// Made-up data.
const category: MixCategory = {
  name: 'Hail',
  category_id: 'hail',
  documents: 3,
  unused_documents: 0,
  passages: 9,
  training_passages: 7,
  rows: 60,
  made_up: 2,
  goal: 50,
  missing: 0,
  spare: 0,
  state: 'enough',
};

const mix: Mix = {
  plan: {
    version: 1,
    settings: {
      goal: 50,
      goals: { 'Data protection': 10 },
      most_made_up: 50,
      most_unanswered: 20,
      most_refusals: 5,
      refusals: [],
      wordings: [],
    },
    created_by: 'The app',
    created_at: null,
  },
  counts: { rows: 200, made_up: 40, unanswered: 10, refusals: 20, made_up_in_test: 0 },
  categories: [
    { ...category, name: 'Data protection', rows: 0, goal: 10, missing: 10, state: 'no_documents' },
    category,
    { ...category, name: 'Travel', rows: 12, missing: 38, state: 'short' },
    { ...category, name: 'Water', rows: 55, made_up: 9, spare: 5, state: 'too_many_made_up' },
    { ...category, name: null, category_id: null, goal: 0, rows: 4 },
  ],
  allowed: null,
  to_look_for_again: 0,
  warnings: [],
};

const topic = {
  topic: 'Advice on taxes',
  answer: 'I cannot help with taxes. Please ask a tax adviser.',
  examples: ['Can I deduct my train ticket?', 'How do I pay less tax?'],
};
const withTopic: Mix = {
  ...mix,
  plan: { ...mix.plan, settings: { ...mix.plan.settings, refusals: [topic] } },
};

const estimate = {
  steps: 8,
  rows: 38,
  input_tokens: 9000,
  output_tokens: 2000,
  cost_micros: 1_250_000,
  currency: 'USD',
  seconds: 95,
};

const preview: Preview = {
  passages: [
    {
      chunk_id: 'c1',
      document_name: 'Sample travel policy.pdf',
      heading: 'Trains',
      text: 'Staff book trains in second class.',
      pairs: [
        [
          { role: 'user', content: 'I visit a customer by train. Which class?', learn: true },
          { role: 'assistant', content: 'Second class.', learn: true },
        ],
      ],
      failure: null,
    },
  ],
  estimate,
  warnings: [],
};

function play(more: Record<string, Answer | (() => Answer)> = {}, found = mix) {
  return playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/passages`]: [200, []],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/mix`]: [200, found],
    ...more,
  });
}

/** What the screen sent last with a method to a path with this end. */
function sent(request: ReturnType<typeof playEngine>, method: string, end: string) {
  const call = request.mock.calls.findLast(
    ([it]) => it.method === method && it.path.endsWith(end),
  )?.[0];
  return call && JSON.parse(String(call.body));
}

const rowOf = (table: HTMLElement, name: string) => {
  const found = within(table).getByRole('rowheader', { name }).closest('tr');
  if (!found) throw new Error(`No row ${name}`);
  return within(found);
};

it('names the state of each category in words, and what to do about it', async () => {
  const request = play({ [`POST /versions/${ID}/made-up/take-out`]: [200, { count: 5 }] });
  open(`/datasets/versions/${ID}?part=mix`);

  const categories = await screen.findByRole('table', { name: 'Categories and their goals' });
  const empty = rowOf(categories, 'Data protection');
  expect(empty.getByText('No documents')).toBeDefined();
  expect(empty.getByRole('link', { name: 'Add documents' }).getAttribute('href')).toBe('/sources');
  expect(rowOf(categories, 'Hail').getByText('Enough')).toBeDefined();
  expect(rowOf(categories, 'Travel').getByText('38 missing')).toBeDefined();
  expect(rowOf(categories, 'No category').getByText('No goal')).toBeDefined();

  const kinds = screen.getByRole('table', { name: 'Kinds of rows and their limits' });
  expect(rowOf(kinds, 'Made-up rows').getByText('Within the limit')).toBeDefined();
  expect(rowOf(kinds, 'Refusals').getByText('Above the limit')).toBeDefined();

  const button = rowOf(categories, 'Water').getByRole('button', {
    name: 'Take 5 made-up rows out of Water',
  });
  fireEvent.click(button);
  await waitFor(() =>
    expect(sent(request, 'POST', '/take-out')).toEqual({
      category: 'Water',
      count: 5,
      only_test: false,
    }),
  );
});

it('saves goals, also for a category that has no documents yet', async () => {
  const request = play({ [`PUT /versions/${ID}/mix`]: [200, mix.plan] });
  open(`/datasets/versions/${ID}?part=mix`);
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));

  const type = (label: RegExp | string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  expect(screen.getByLabelText<HTMLInputElement>(/^Data protection/).value).toBe('10');
  type(/^Travel/, 'many');
  type(/^Refusals, at most/, '101');
  fireEvent.click(screen.getByRole('button', { name: 'Save goals' }));
  await screen.findByText('Enter a whole number of 0 or more.');
  expect(screen.getByText('Enter a whole number from 0 to 100.')).toBeDefined();
  expect(sent(request, 'PUT', '/mix')).toBeUndefined();

  type(/^Travel/, '30');
  type(/^Refusals, at most/, '3');
  type(/^Name \(/, 'Parking');
  type(/^Goal \(/, '5');
  type(/^How the model says/, 'I find nothing on this.\n\nNo document says this.');
  fireEvent.click(screen.getByRole('button', { name: 'Save goals' }));
  await waitFor(() =>
    expect(sent(request, 'PUT', '/mix')).toEqual({
      goal: 50,
      goals: { 'Data protection': 10, Travel: 30, Parking: 5 },
      most_made_up: 50,
      most_unanswered: 20,
      most_refusals: 3,
      refusals: [],
      wordings: ['I find nothing on this.', 'No document says this.'],
    }),
  );
});

it('makes up rows for a thin category after a preview', async () => {
  const request = play({
    [`POST /versions/${ID}/made-up/preview`]: [200, preview],
    [`POST /versions/${ID}/made-up`]: [201, {}],
  });
  open(`/datasets/versions/${ID}?part=mix`);
  fireEvent.click(await screen.findByRole('button', { name: 'Make up rows' }));

  const chosen = await screen.findByRole<HTMLInputElement>('radio', {
    name: /Made-up questions for thin categories/,
  });
  expect(chosen.checked).toBe(true);
  // Only what misses its goal and has a passage on the training side can be filled.
  fireEvent.click(await screen.findByLabelText('Travel (38 missing)'));
  expect(screen.queryByLabelText(/^Hail/)).toBeNull();
  await screen.findByRole('option', { name: /Sample teacher/ });
  fireEvent.change(screen.getByLabelText('Teacher'), { target: { value: 'sample-teacher' } });
  await waitFor(() => {
    fireEvent.click(screen.getByRole('button', { name: 'Try five passages' }));
    expect(sent(request, 'POST', '/made-up/preview')).toBeDefined();
  });
  await screen.findByText('I visit a customer by train. Which class?');
  fireEvent.click(await screen.findByRole('button', { name: 'Make up rows, about 38' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/made-up')).toEqual({
      model_id: 'sample-teacher',
      categories: ['Travel'],
    }),
  );
});

it('writes questions that no document answers', async () => {
  const request = play({
    [`POST /versions/${ID}/unanswered/preview`]: [200, preview],
    [`POST /versions/${ID}/unanswered`]: [201, {}],
  });
  open(`/datasets/versions/${ID}?part=make`);
  fireEvent.click(await screen.findByLabelText(/Questions that your documents do not answer/));
  const count = await screen.findByLabelText(/^Questions, at most/);
  await screen.findByRole('option', { name: /Sample teacher/ });
  fireEvent.change(screen.getByLabelText('Teacher'), { target: { value: 'sample-teacher' } });
  fireEvent.change(count, { target: { value: '0' } });
  expect(screen.getByText('Enter a whole number of 1 or more.')).toBeDefined();
  fireEvent.change(count, { target: { value: '30' } });
  await waitFor(() => {
    fireEvent.click(screen.getByRole('button', { name: 'Try five passages' }));
    expect(sent(request, 'POST', '/unanswered/preview')).toBeDefined();
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Write questions, about 38' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/unanswered')).toEqual({
      model_id: 'sample-teacher',
      categories: [],
      count: 30,
    }),
  );
});

it('keeps a list of what to refuse, and makes rows from it without a teacher', async () => {
  const found: RefusalPreview = {
    topics: [{ topic: topic.topic, answer: topic.answer, messages: topic.examples, failure: null }],
    examples: 2,
    estimate: null,
    warnings: ['Only 2 more refusals fit below the limit of 5%.'],
  };
  let current = mix;
  const request = play({
    [`GET /versions/${ID}/mix`]: () => [200, current],
    [`PUT /versions/${ID}/mix`]: () => {
      current = withTopic;
      return [200, withTopic.plan];
    },
    [`POST /versions/${ID}/refusals/preview`]: [200, found],
    [`POST /versions/${ID}/refusals`]: [201, { added: 2, run: null }],
  });
  open(`/datasets/versions/${ID}?part=make`);
  fireEvent.click(await screen.findByLabelText(/Messages that the model should refuse/));
  fireEvent.click(await screen.findByRole('button', { name: 'Write the list' }));

  fireEvent.click(await screen.findByRole('button', { name: 'Add entry' }));
  const dialog = within(await screen.findByRole('dialog', { name: 'Add something to refuse' }));
  fireEvent.click(dialog.getByRole('button', { name: 'Save entry' }));
  await dialog.findByText('Say what to refuse.');
  const type = (label: RegExp, value: string) =>
    fireEvent.change(dialog.getByLabelText(label), { target: { value } });
  type(/^What to refuse/, topic.topic);
  type(/^What the model says then/, topic.answer);
  type(/^Examples/, topic.examples.join('\n'));
  fireEvent.click(dialog.getByRole('button', { name: 'Save entry' }));
  await screen.findByText('2 examples');
  expect(sent(request, 'PUT', '/mix').refusals).toEqual([topic]);

  fireEvent.click(screen.getByRole('tab', { name: 'Make rows' }));
  fireEvent.click(await screen.findByLabelText(/Messages that the model should refuse/));
  fireEvent.click(await screen.findByRole('button', { name: 'Show a preview' }));
  await screen.findByText('Can I deduct my train ticket?');
  expect(screen.getByText('Only 2 more refusals fit below the limit of 5%.')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Add refusals' }));
  await screen.findByText('2 rows were added.');
  expect(sent(request, 'POST', '/refusals')).toEqual({ model_id: null, per_topic: 20 });
});

it('takes made-up rows out of the test data, or allows them with a reason', async () => {
  const request = play(
    {
      [`POST /versions/${ID}/made-up/take-out`]: [200, { count: 3 }],
      [`PUT /versions/${ID}/made-up/in-test`]: [204, null],
    },
    { ...mix, counts: { ...mix.counts, made_up_in_test: 3 } },
  );
  open(`/datasets/versions/${ID}?part=mix`);
  await screen.findByText('3 made-up rows are in the test data');
  fireEvent.click(screen.getByRole('button', { name: 'Take them out of the test data' }));
  await waitFor(() => expect(sent(request, 'POST', '/take-out')).toEqual({ only_test: true }));

  fireEvent.click(screen.getByRole('button', { name: 'Allow with a reason' }));
  const dialog = within(
    await screen.findByRole('dialog', { name: 'Allow made-up rows in the test data?' }),
  );
  fireEvent.click(dialog.getByRole('button', { name: 'Allow made-up test rows' }));
  await dialog.findByText('Write a reason.');
  fireEvent.change(dialog.getByLabelText('Reason'), { target: { value: 'No real claim yet.' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Allow made-up test rows' }));
  await waitFor(() =>
    expect(sent(request, 'PUT', '/in-test')).toEqual({ reason: 'No real claim yet.' }),
  );
});

it('lets the check look again when documents changed', async () => {
  const request = play(
    { [`POST /versions/${ID}/unanswered/look-again`]: [200, { count: 4 }] },
    { ...mix, to_look_for_again: 4 },
  );
  open(`/datasets/versions/${ID}?part=mix`);
  await screen.findByText('Documents changed after 4 questions were looked for');
  fireEvent.click(screen.getByRole('button', { name: 'Look for them again' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([it]) => it.path.endsWith('/look-again'))).toBe(true),
  );
});

it('changes nothing in a frozen version', async () => {
  const frozen = { ...details, version: { ...version, state: 'frozen' as const } };
  play({ [`GET /versions/${ID}`]: [200, frozen] }, withTopic);
  open(`/datasets/versions/${ID}?part=mix`);
  await screen.findByText('Advice on taxes');
  for (const name of [
    'Change',
    'Make up rows',
    'Add entry',
    'Remove Advice on taxes from the list',
  ])
    expect(screen.queryByRole('button', { name })).toBeNull();
});

it('shows where the answer to a question was looked for', async () => {
  const question: Row = { ...row, purpose: 'not_in_documents', check: 'passed' };
  play({
    [`GET /versions/${ID}/rows`]: [200, one(question)],
    [`GET /versions/${ID}/rows/${ROW}`]: [
      200,
      {
        ...rowDetails,
        row: question,
        support: {
          result: 'passed',
          reason: 'No passage names an amount for hail.',
          sentence: null,
          chunk_id: null,
          findings: [],
          judge: 'sample-judge',
          own_work: false,
          checked_at: '2026-12-25T09:00:00Z',
          looked: {
            passages: 412,
            documents: 31,
            searched_at: '2026-12-25T09:00:00Z',
            closest: [
              {
                chunk_id: 'c7',
                document_id: 'd7',
                document_name: 'Sample storm guide.pdf',
                heading: null,
                page: 3,
                text: 'Storm damage is reported within a week.',
              },
            ],
          },
        },
      },
    ],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  await panel.findByText('Do the documents really not answer it?');
  expect(panel.getByText(/Looked for in 412 passages of 31 documents/)).toBeDefined();
  expect(panel.getByText('Storm damage is reported within a week.')).toBeDefined();
  expect(panel.getByText('Sample storm guide.pdf, page 3')).toBeDefined();
  expect(panel.getByText('say that the documents have no answer')).toBeDefined();
});
