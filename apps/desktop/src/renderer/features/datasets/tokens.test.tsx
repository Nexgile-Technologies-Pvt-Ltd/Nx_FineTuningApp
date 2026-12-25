import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { TokenCount, TokenPreview, TokenTotals } from './api';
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
  sent,
  teacher,
} from './testing';
import { stretches } from './TokensTab';

prepare();

// Made-up data.
const token = (text: string, counts = false, mark = false) => ({ text, counts, mark });
const preview: TokenPreview = {
  form: 'conversation',
  fate: 'whole',
  max_length: 2048,
  reason: null,
  findings: [],
  marks_twice: [],
  added_by_template: null,
  exact: true,
  why_not_exact: null,
  sides: [
    {
      name: 'conversation',
      count: 8,
      counted: 4,
      parts: [
        { start: 2, end: 4 },
        { start: 6, end: 8 },
      ],
      tokens: [
        token('<|user|>', false, true),
        token('One?\n'),
        token('First'),
        token('<|end|>', true, true),
        token('<|user|>', false, true),
        token('Two?'),
        token('Second', true),
        token('<|end|>', true, true),
      ],
    },
  ],
};

const totals: TokenTotals = {
  form: 'conversation',
  train_rows: 90,
  validation_rows: 8,
  cut_rows: 3,
  dropped_rows: 2,
  split_rows: 0,
  longest_tokens: 3000,
  total_tokens: 10_000,
  answer_tokens: 2_500,
  only_last_answer: 0,
  marks_twice: 0,
  dropped: [{ row_id: ROW, reason: 'The question alone is longer than 2048 tokens.' }],
  twice: [],
};

const count: TokenCount = {
  max_length: 2048,
  rows: 100,
  job_id: '01900000-0000-7000-8000-0000000000e1',
  state: 'succeeded',
  percent: 100,
  detail: null,
  next_step: null,
  is_current: true,
  counted_at: '2026-12-25T09:00:00Z',
  totals: [totals],
};

const notYet: TokenCount = { ...count, job_id: null, state: null, percent: null, totals: [] };

function play(
  found: { preview?: Partial<TokenPreview>; count?: TokenCount } = {},
  more: Record<string, Answer | (() => Answer)> = {},
) {
  return playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/tokens`]: [200, found.count ?? notYet],
    [`POST /versions/${ID}/tokens`]: [202, count],
    [`GET /versions/${ID}/rows/${ROW}/tokens`]: [200, { ...preview, ...found.preview }],
    ...more,
  });
}

async function choose() {
  open(`/datasets/versions/${ID}?part=tokens`);
  const field = await screen.findByRole('combobox', { name: /Base model/ });
  await within(field).findByRole('option', { name: /Sample teacher/ });
  fireEvent.change(field, { target: { value: 'sample-teacher' } });
}

async function openRow() {
  await choose();
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  return screen.findByRole('heading', { name: 'The conversation' });
}

it('asks for a model first, because each one cuts text in its own way', async () => {
  play();
  open(`/datasets/versions/${ID}?part=tokens`);
  expect(await screen.findByText('Choose a base model')).toBeDefined();
});

it('shows each counted part of a row, and says in words what counts', async () => {
  play();
  await openRow();
  expect(screen.getByText(/8 tokens, and 4 of them count/)).toBeDefined();
  expect(screen.getAllByText('Read, does not count: 2 tokens')).toHaveLength(2);
  expect(screen.getByText('Counts, part 1 of 2: 2 tokens')).toBeDefined();
  expect(screen.getByText('Counts, part 2 of 2: 2 tokens')).toBeDefined();
  expect(screen.getByText('Second')).toBeDefined();
});

it('marks where the row is cut', async () => {
  play({ preview: { fate: 'cut', max_length: 7 } });
  await openRow();
  expect(screen.getByText('The end is cut after 7 tokens')).toBeDefined();
  expect(screen.getByText('Cut away: 1 token')).toBeDefined();
});

it('says when nothing counts, when a mark stands twice, and what the template adds', async () => {
  play({
    preview: {
      fate: 'left_out',
      reason: 'The conversation has no answer to learn from.',
      findings: ['nothing_counts', 'mark_twice', 'added_by_template', 'answers_skipped'],
      marks_twice: ['<|end|>'],
      added_by_template: 'You are a sample assistant.',
      exact: false,
      why_not_exact: 'The training pack is not installed here.',
    },
  });
  await openRow();
  expect(screen.getByText(/the training leaves it out/)).toBeDefined();
  expect(screen.getByText('The conversation has no answer to learn from.')).toBeDefined();
  expect(screen.getByText('A start or end mark stands twice in a row')).toBeDefined();
  expect(screen.getByText('You are a sample assistant.')).toBeDefined();
  expect(screen.getByText('Only the last answer counts')).toBeDefined();
  expect(screen.getByText(/The training pack is not installed here/)).toBeDefined();
});

it('shows the next step when the model has no chat template', async () => {
  play(
    {},
    {
      [`GET /versions/${ID}/rows/${ROW}/tokens`]: [
        409,
        {
          code: 'datasets.no_chat_template',
          detail: 'The base model has no chat template.',
          next_step: 'Import it again with its chat template.',
        },
      ],
    },
  );
  await choose();
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  expect(await screen.findByText(/Import it again with its chat template/)).toBeDefined();
});

it('loads the rest of a long row', async () => {
  const [side] = preview.sides;
  if (!side) throw new Error('no side');
  let calls = 0;
  play(
    {},
    {
      [`GET /versions/${ID}/rows/${ROW}/tokens`]: () => {
        calls += 1;
        const tokens = calls === 1 ? side.tokens.slice(0, 6) : side.tokens.slice(6);
        return [200, { ...preview, sides: [{ ...side, tokens }] }];
      },
    },
  );
  await openRow();
  expect(screen.queryByText('Second')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show more tokens' }));
  expect(await screen.findByText('Second')).toBeDefined();
  expect(screen.queryByRole('button', { name: 'Show more tokens' })).toBeNull();
});

it('counts all rows, and shows the numbers of the training log', async () => {
  let started = false;
  const request = play(
    {},
    {
      [`GET /versions/${ID}/tokens`]: () => [200, started ? count : notYet],
      [`POST /versions/${ID}/tokens`]: () => {
        started = true;
        return [202, { ...count, state: 'queued' }];
      },
    },
  );
  await choose();
  fireEvent.click(await screen.findByRole('button', { name: 'Count all rows' }));
  expect(await screen.findByText('2,500 (25%)')).toBeDefined();
  expect(sent(request, 'POST', '/tokens')).toEqual({
    model_id: 'sample-teacher',
    max_length: 2048,
  });
  expect(screen.getByText('3 of 98')).toBeDefined();
  expect(screen.getByText('2 rows have nothing that counts')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Open row 1' }));
  expect(await screen.findByRole('heading', { name: 'The conversation' })).toBeDefined();
});

it('says when the numbers are out of date or the count has stopped', async () => {
  play({ count: { ...count, is_current: false } });
  await choose();
  expect(await screen.findByText('These numbers are out of date')).toBeDefined();
});

it('offers to count again after a failure', async () => {
  play({
    count: { ...count, state: 'failed', totals: [], detail: 'It has no chat template.' },
  });
  await choose();
  expect(await screen.findByText(/It has no chat template/)).toBeDefined();
  expect(screen.getByRole('button', { name: 'Count again' })).toBeDefined();
});

it('counts with another length limit once the typing has stopped', async () => {
  const request = play();
  await choose();
  fireEvent.change(screen.getByRole('textbox', { name: /Length limit/ }), {
    target: { value: '4' },
  });
  expect(await screen.findByText(/Enter a whole number from 8/)).toBeDefined();
  fireEvent.change(screen.getByRole('textbox', { name: /Length limit/ }), {
    target: { value: '512' },
  });
  await waitFor(() =>
    expect(request.mock.calls.some(([it]) => it.path.includes('max_length=512'))).toBe(true),
  );
  expect(request.mock.calls.some(([it]) => it.path.includes('max_length=4&'))).toBe(false);
});

it('never counts with the length limit from before', async () => {
  const request = play();
  await choose();
  const button = () => screen.findByRole('button', { name: /^Count/ });
  await button();
  fireEvent.change(screen.getByRole('textbox', { name: /Length limit/ }), {
    target: { value: '512' },
  });
  // Faster than the page.
  fireEvent.click(await button());
  expect(screen.getByText('The page takes over the new length limit.')).toBeDefined();
  expect(sent(request, 'POST', '/tokens')).toBeUndefined();
  await waitFor(() =>
    expect(screen.queryByText('The page takes over the new length limit.')).toBeNull(),
  );
  fireEvent.click(await button());
  await waitFor(() => expect(sent(request, 'POST', '/tokens')).toMatchObject({ max_length: 512 }));
});

it('divides a row at its parts and at the cut', () => {
  const [side] = preview.sides;
  if (!side) throw new Error('no side');
  expect(stretches(side, 7).map((it) => [it.start, it.end, it.part, it.isCut])).toEqual([
    [0, 2, null, false],
    [2, 4, 1, false],
    [4, 6, null, false],
    [6, 7, 2, false],
    [7, 8, 2, true],
  ]);
  expect(stretches(side, null)).toHaveLength(4);
});
