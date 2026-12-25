import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { Review, ReviewItem, RowDetails, Share } from './api';
import { nextPlace } from './ReviewScreen';
import {
  type Answer,
  details,
  ID,
  open,
  playEngine,
  prepare,
  ROW,
  row,
  rowDetails,
} from './testing';

prepare();

// Made-up data.
const SECOND = '01900000-0000-7000-8000-0000000000b2';
const SAMPLE = '01900000-0000-7000-8000-0000000000c1';
const share: Share = {
  accepted: 27,
  reviewed: 30,
  rows: 400,
  share: 0.9,
  low: 0.75,
  high: 0.96,
  needed: 12,
};

const item = (row_id: string, state: ReviewItem['state'] = 'open'): ReviewItem => ({
  row_id,
  state,
  old_rubric: false,
});

const review: Review = {
  rubric: {
    version: 2,
    points: ['The passage says it.', 'The tone is ours.'],
    created_by: 'Kim',
    created_at: '2026-12-25T09:00:00Z',
  },
  sample: {
    id: SAMPLE,
    method: 'random',
    created_by: 'Kim',
    created_at: '2026-12-25T09:00:00Z',
    items: [item(ROW), item(SECOND)],
  },
  whole: null,
  categories: [],
  decisions: {},
  old_rubric: 0,
  edited_waiting: 0,
  edited_rejected: 0,
  seconds: null,
  hint: null,
};

const other: RowDetails = {
  ...rowDetails,
  row: {
    ...row,
    row_id: SECOND,
    messages: [
      { role: 'user', content: 'Who approves it?', learn: true },
      { role: 'assistant', content: 'The branch.', learn: true },
    ],
  },
};

const DECIDE = `/versions/${ID}/review/rows`;
const played = (more: Record<string, Answer | (() => Answer)> = {}) =>
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, { items: [], next_cursor: null }],
    [`GET /versions/${ID}/review`]: [200, review],
    [`GET /versions/${ID}/rows/${ROW}`]: [200, rowDetails],
    [`GET /versions/${ID}/rows/${SECOND}`]: [200, other],
    [`PUT ${DECIDE}/${ROW}`]: [200, { hint: null }],
    [`PUT ${DECIDE}/${SECOND}`]: [200, { hint: null }],
    ...more,
  });
const sent = (request: ReturnType<typeof playEngine>) =>
  request.mock.calls
    .filter(([call]) => call.method === 'PUT' && call.path.includes('/review/rows/'))
    .map(([call]) => ({ row: call.path.split('/').at(-1), ...JSON.parse(String(call.body)) }));
const press = (key: string, more = {}) =>
  fireEvent.keyDown(document.activeElement ?? document.body, { key, ...more });

/** The row is on the screen and has the focus, so the keys work. */
async function atRow(text: string) {
  await screen.findAllByText(text);
  await waitFor(() =>
    expect(document.activeElement).toBe(screen.getByRole('region', { name: 'Row to review' })),
  );
}

it('reviews every row with the keys alone', async () => {
  const request = played();
  open(`/datasets/versions/${ID}/review`);
  await atRow('What does it pay for hail?');
  press('a');
  await atRow('Who approves it?');

  press('r');
  const form = await screen.findByRole('form', { name: 'Reject the row' });
  await waitFor(() =>
    expect(document.activeElement).toBe(within(form).getAllByRole('checkbox')[0]),
  );
  // A rejection needs a reason.
  press('Enter');
  await within(form).findByText('Choose a point that it did not meet, or write a sentence.');
  press('2');
  press('Enter');

  await screen.findByText('Every row has a decision');
  expect(sent(request)).toMatchObject([
    { row: ROW, decision: 'accept', points: [], comment: '' },
    { row: SECOND, decision: 'reject', points: [2], comment: '' },
  ]);
  expect(sent(request)[0].seconds).toBeGreaterThanOrEqual(0);
});

it('saves an edit with the new text and its reason', async () => {
  const request = played();
  open(`/datasets/versions/${ID}/review`);
  await atRow('What does it pay for hail?');
  press('E');
  const answer = await screen.findByLabelText('Answer');
  await waitFor(() => expect(document.activeElement).toBe(answer));
  press('Enter', { ctrlKey: true });
  await screen.findByText('Change the text first, or cancel and accept the row as it is.');
  fireEvent.change(answer, { target: { value: 'The repair, up to the insured sum.' } });
  // A letter in a text is a letter, and no decision.
  press('a');
  fireEvent.change(screen.getByLabelText('In your words'), { target: { value: 'No limit.' } });
  press('Enter', { ctrlKey: true });

  await atRow('Who approves it?');
  expect(sent(request)).toMatchObject([
    {
      decision: 'edit',
      points: [],
      comment: 'No limit.',
      messages: [
        { role: 'user', content: 'What does it pay for hail?' },
        { role: 'assistant', content: 'The repair, up to the insured sum.' },
      ],
    },
  ]);
});

it('keeps the row on the screen when the decision was not stored', async () => {
  played({
    [`PUT ${DECIDE}/${ROW}`]: [
      409,
      {
        title: 'The row is gone',
        status: 409,
        code: 'datasets.row_not_found',
        detail: 'Somebody removed it.',
        next_step: 'Go on with the next row.',
      },
    ],
  });
  open(`/datasets/versions/${ID}/review`);
  await atRow('What does it pay for hail?');
  press('a');
  await screen.findByText(/Go on with the next row/);
  expect(screen.getByText('What does it pay for hail?')).toBeDefined();
  expect(screen.getByText('Row 1 of 2')).toBeDefined();
});

it('goes back to skipped rows at the end, and says when rows were accepted very quickly', async () => {
  const skipped = `PUT /versions/${ID}/review/samples/${SAMPLE}/skipped/${ROW}`;
  played({
    [skipped]: [204, null],
    [`PUT ${DECIDE}/${SECOND}`]: [200, { hint: { rows: 10, seconds: 1.4 } }],
  });
  open(`/datasets/versions/${ID}/review`);
  await atRow('What does it pay for hail?');
  press('s');
  await atRow('Who approves it?');
  press('a');
  await atRow('What does it pay for hail?');
  expect(screen.getByText('Skipped before')).toBeDefined();
  expect(screen.getByText(/You accepted the last 10 rows in about 1 second each/)).toBeDefined();
});

it('shows the earlier decision and the original beside an edited row', async () => {
  played({
    [`GET /versions/${ID}/review`]: [
      200,
      {
        ...review,
        sample: {
          ...review.sample,
          items: [{ row_id: ROW, state: 'edited', old_rubric: true }],
        },
      },
    ],
    [`GET /versions/${ID}/rows/${ROW}`]: [
      200,
      {
        ...rowDetails,
        original: {
          ...row,
          messages: [
            { role: 'user', content: 'What does it pay for hail?', learn: true },
            { role: 'assistant', content: 'Nothing.', learn: true },
          ],
        },
        review: {
          decision: 'edit',
          points: ['The passage says it.'],
          comment: 'It pays the repair.',
          decided_by: 'Robin',
          decided_at: '2026-12-25T09:30:00Z',
          seconds: 12,
          rubric_version: 1,
          old_rubric: true,
        },
      } satisfies RowDetails,
    ],
  });
  open(`/datasets/versions/${ID}/review`);
  await screen.findByText('Every row has a decision');
  fireEvent.click(screen.getByRole('button', { name: 'Look at them again' }));
  await atRow('What does it pay for hail?');
  expect(screen.getByText(/^Edited by Robin/)).toBeDefined();
  expect(screen.getByText('It pays the repair.')).toBeDefined();
  expect(screen.getByText(/which was changed after this decision/)).toBeDefined();
  expect(screen.getByText('With an older rubric')).toBeDefined();
  expect(screen.getByText('Nothing.')).toBeDefined();
});

it('says what the sample means for the whole set, and starts a new one', async () => {
  const request = played({
    [`GET /versions/${ID}/review`]: [
      200,
      {
        ...review,
        whole: share,
        categories: [{ ...share, category: 'Hail', reviewed: 4, needed: 26 }],
        decisions: { accept: 27, edit: 2, reject: 1 },
        old_rubric: 3,
        edited_rejected: 1,
        seconds: 21,
      } satisfies Review,
    ],
    [`POST /versions/${ID}/review/samples`]: [201, review.sample],
  });
  const router = open(`/datasets/versions/${ID}?part=review`);
  await screen.findByText(/The true share lies between 75% and 96%, at 95 %/);
  expect(screen.getByText(/Review about 12 more rows/)).toBeDefined();
  expect(
    screen.getByText(/3 decisions were made with an older version of the rubric/),
  ).toBeDefined();
  expect(screen.getByText('The check rejected 1 edited row')).toBeDefined();
  const line = screen.getByRole('row', { name: /^Hail/ });
  expect(within(line).getByText('26 more')).toBeDefined();

  fireEvent.click(screen.getByRole('button', { name: 'New sample' }));
  const form = within(screen.getByRole('region', { name: 'New sample' }));
  fireEvent.click(form.getByLabelText('Most doubtful first'));
  fireEvent.change(form.getByLabelText('How many rows'), { target: { value: '25' } });
  fireEvent.click(form.getByRole('button', { name: 'Start the review' }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/datasets/versions/${ID}/review`),
  );
  const call = request.mock.calls.find(([it]) => it.path.endsWith('/review/samples'))?.[0];
  expect(JSON.parse(String(call?.body))).toEqual({ method: 'doubtful', size: 25 });
});

it('does not speak for the whole set after a sample of doubtful rows', async () => {
  played({
    [`GET /versions/${ID}/review`]: [200, { ...review, decisions: { reject: 5 } }],
  });
  open(`/datasets/versions/${ID}?part=review`);
  await screen.findByText('These decisions say nothing about the whole set');
  expect(screen.queryByText(/accepted as written/)).toBeNull();
});

it('changes the rubric, with one point in each line', async () => {
  const request = played({ 'PUT /rubric': [200, review.rubric] });
  open(`/datasets/versions/${ID}?part=review`);
  fireEvent.click(await screen.findByRole('button', { name: 'Change the rubric' }));
  const points = screen.getByLabelText('What a good row does');
  fireEvent.change(points, { target: { value: ' ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save rubric' }));
  await screen.findByText('Write at least one point.');
  fireEvent.change(points, { target: { value: 'It is right.\n\n  It is short. ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save rubric' }));
  await screen.findByRole('button', { name: 'Change the rubric' });
  const call = request.mock.calls.find(([it]) => it.path.endsWith('/rubric'))?.[0];
  expect(JSON.parse(String(call?.body))).toMatchObject({
    points: ['It is right.', 'It is short.'],
    line_id: null,
  });
});

it('opens the row that a link names', async () => {
  played();
  open(`/datasets/versions/${ID}?row=${ROW}`);
  await screen.findByText('What does it pay for hail?');
});

it('finds the next open row, then the skipped ones', () => {
  const items = [item('a', 'skipped'), item('b'), item('c', 'accepted'), item('d')];
  expect(nextPlace(items, -1)).toBe(1);
  expect(nextPlace(items, 1)).toBe(3);
  expect(nextPlace(items, 3)).toBe(1);
  expect(nextPlace([item('a', 'skipped'), item('b', 'edited')], 1)).toBe(0);
  expect(nextPlace([item('a', 'rejected')], -1)).toBeNull();
});
