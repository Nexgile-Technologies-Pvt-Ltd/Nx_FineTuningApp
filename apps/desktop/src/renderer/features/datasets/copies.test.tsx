import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { Copies, Row, RowGroup, Ruling } from './api';
import {
  type Answer,
  details,
  ID,
  one,
  open,
  playEngine,
  prepare,
  row,
  sent,
  teacher,
  version,
} from './testing';

prepare();

// Made-up data.
const copies: Copies = {
  rows_checked: 20,
  copies: 1,
  spare_rows: 2,
  merged: 0,
  contradictions: 1,
  unclear: 0,
  decisions: 0,
  complete: true,
  checked_at: '2026-12-25T09:00:00Z',
  out_of_date: false,
  can_send_back: false,
};

const said = (id: string, text: string): Row => ({
  ...row,
  row_id: `01900000-0000-7000-8000-0000000000${id}`,
  messages: [
    { role: 'user', content: 'How much may a hotel cost?', learn: true },
    { role: 'assistant', content: text, learn: true },
  ],
});

const from = (name: string, page: number) => ({
  document_id: name,
  name: `${name}.pdf`,
  folder: 'Rules',
  version: '3',
  page,
  last_page: null,
  heading: null,
});

const group: RowGroup = {
  name: 'aaaa',
  number: 1,
  kind: 'contradiction',
  merged: false,
  reason: 'One answer says 140, the other one says 120.',
  answers: [
    {
      number: 1,
      row_count: 3,
      rows: [{ row: said('c1', 'Up to 140 euros.'), sources: [from('Travel policy', 2)] }],
    },
    {
      number: 2,
      row_count: 1,
      rows: [{ row: said('c2', 'Up to 120 euros.'), sources: [from('Old guide', 7)] }],
    },
  ],
  suggested: null,
};

const same: RowGroup = {
  ...group,
  name: 'bbbb',
  kind: 'copies',
  reason: '',
  answers: [
    {
      number: 1,
      row_count: 3,
      rows: ['d1', 'd2', 'd3'].map((id) => ({ row: said(id, 'Up to 140 euros.'), sources: [] })),
    },
  ],
  suggested: said('d2', '').row_id,
};

const ruling: Ruling = {
  id: '01900000-0000-7000-8000-0000000000e1',
  state: 'active',
  dismissed: false,
  sent_back: false,
  comment: 'The travel policy counts.',
  decided_by: 'Kim',
  decided_at: '2026-12-25T10:00:00Z',
  ended: null,
  answers: group.answers.map((it) => ({ ...it, keep: it.number === 1, condition: null })),
};

function play(more: Record<string, Answer | (() => Answer)> = {}, found: Partial<Copies> = {}) {
  return playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/copies`]: [200, { ...copies, ...found }],
    [`GET /versions/${ID}/copies/groups`]: [200, one(group)],
    [`GET /versions/${ID}/copies/decisions`]: [200, []],
    [`GET /versions/${ID}/copies/to-compare`]: [200, { in_groups: 1, alike: 4, complete: true }],
    [`POST /versions/${ID}/copies/groups/aaaa/decide`]: [200, ruling],
    [`POST /versions/${ID}/copies/dismiss`]: [200, { count: 1 }],
    ...more,
  });
}

const start = () => open(`/datasets/versions/${ID}?part=copies`);
const conflict = async () =>
  within(await screen.findByRole('article', { name: 'How much may a hotel cost?' }));

it('shows both answers with their sources side by side', async () => {
  play();
  start();
  const shown = await conflict();
  expect(shown.getByText('One answer says 140, the other one says 120.')).toBeDefined();
  const first = within(shown.getByRole('region', { name: 'Answer 1' }));
  expect(first.getByText('Up to 140 euros.')).toBeDefined();
  expect(first.getByText('3 rows say this.')).toBeDefined();
  const second = within(shown.getByRole('region', { name: 'Answer 2' }));
  expect(second.getByText('Up to 120 euros.')).toBeDefined();
  expect(second.getByRole('link', { name: 'Old guide.pdf' }).getAttribute('href')).toBe(
    '/sources/documents/Old%20guide?version=3&page=7',
  );
  expect(screen.getByText(/cannot be frozen until you decide/)).toBeDefined();
});

it('sends one decision for all rows of the group', async () => {
  const request = play();
  start();
  const shown = await conflict();
  fireEvent.click(shown.getByRole('button', { name: 'Decide' }));
  fireEvent.click(shown.getByRole('button', { name: 'Save decision' }));
  expect(await shown.findAllByText('Say for each answer whether it stays.')).toHaveLength(2);

  const first = within(shown.getByRole('group', { name: 'Is answer 1 right?' }));
  const second = within(shown.getByRole('group', { name: 'Is answer 2 right?' }));
  fireEvent.click(first.getByRole('radio', { name: 'Right, keep it' }));
  fireEvent.click(second.getByRole('radio', { name: 'Wrong, leave it out' }));
  fireEvent.change(shown.getByLabelText(/^Why/), { target: { value: 'The policy counts.' } });
  fireEvent.click(shown.getByRole('button', { name: 'Save decision' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/decide')).toEqual({
      answers: [
        { answer: 1, keep: true, condition: null },
        { answer: 2, keep: false, condition: null },
      ],
      comment: 'The policy counts.',
      send_back: false,
    }),
  );
});

it('asks when each answer is right if both stay', async () => {
  const request = play();
  start();
  const shown = await conflict();
  fireEvent.click(shown.getByRole('button', { name: 'Decide' }));
  for (const choice of shown.getAllByRole('radio', { name: 'Right, keep it' })) {
    fireEvent.click(choice);
  }
  fireEvent.click(shown.getByRole('button', { name: 'Save decision' }));
  expect(
    await shown.findAllByText('More than one answer stays, so say when each one is right.'),
  ).toHaveLength(2);
  expect(sent(request, 'POST', '/decide')).toBeUndefined();
  fireEvent.change(shown.getByLabelText('When is answer 1 right?'), {
    target: { value: 'for managers' },
  });
  fireEvent.click(shown.getByRole('button', { name: 'Save decision' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/decide').answers).toEqual([
      { answer: 1, keep: true, condition: 'for managers' },
      { answer: 2, keep: true, condition: null },
    ]),
  );
});

it('offers to send a document back only when the app can do that', async () => {
  const request = play({}, { can_send_back: true });
  start();
  const shown = await conflict();
  fireEvent.click(shown.getByRole('button', { name: 'Decide' }));
  const [first] = shown.getAllByRole('radio', { name: 'Right, keep it' });
  const [, second] = shown.getAllByRole('radio', { name: 'Wrong, leave it out' });
  if (first && second) for (const it of [first, second]) fireEvent.click(it);
  fireEvent.click(shown.getByLabelText(/comes from a document that was read badly/));
  fireEvent.click(shown.getByRole('button', { name: 'Save decision' }));
  await waitFor(() => expect(sent(request, 'POST', '/decide').send_back).toBe(true));
});

it('dismisses a false alarm', async () => {
  const request = play();
  start();
  const shown = await conflict();
  fireEvent.click(shown.getByRole('button', { name: 'Not a contradiction' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/copies/dismiss')).toEqual({ names: ['aaaa'], comment: '' }),
  );
});

it('keeps all answers that nobody has compared, after a question', async () => {
  const request = play({}, { contradictions: 0, unclear: 3 });
  start();
  fireEvent.click(await screen.findByRole('button', { name: 'None of them contradict' }));
  const dialog = within(
    await screen.findByRole('alertdialog', { name: 'Keep all answers of 3 questions?' }),
  );
  expect(sent(request, 'POST', '/copies/dismiss')).toBeUndefined();
  fireEvent.click(dialog.getByRole('button', { name: 'Keep all answers' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/copies/dismiss')).toEqual({ names: null, comment: '' }),
  );
});

it('saves a note for the owners of the documents', async () => {
  const request = play({
    [`POST /versions/${ID}/copies/note`]: [200, { text: '# Documents that do not agree' }],
  });
  URL.createObjectURL = vi.fn(() => 'blob:sample');
  URL.revokeObjectURL = vi.fn();
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  start();
  const shown = await conflict();
  fireEvent.click(shown.getByRole('button', { name: 'Save a note for the owners' }));
  await waitFor(() => expect(click).toHaveBeenCalled());
  expect(sent(request, 'POST', '/copies/note')).toEqual({ names: ['aaaa'], decisions: [] });
  click.mockRestore();
});

it('merges all copies, or keeps the row that a person chooses', async () => {
  const request = play(
    {
      [`GET /versions/${ID}/copies/groups`]: [200, one(same)],
      [`POST /versions/${ID}/copies/merge`]: [200, { count: 2 }],
    },
    { contradictions: 0 },
  );
  start();
  fireEvent.click(await screen.findByRole('button', { name: 'Merge all, leave out 2 rows' }));
  await waitFor(() => expect(sent(request, 'POST', '/merge')).toEqual({ groups: null }));

  fireEvent.click(await screen.findByRole('button', { name: /^Choose the row to keep/ }));
  const dialog = within(await screen.findByRole('dialog', { name: 'Which row stays?' }));
  expect(dialog.getAllByText('Suggested')).toHaveLength(1);
  const [, , third] = dialog.getAllByRole('button', { name: /^Keep row/ });
  if (third) fireEvent.click(third);
  await waitFor(() =>
    expect(sent(request, 'POST', '/merge')).toEqual({
      groups: [{ name: 'bbbb', keep: said('d3', '').row_id }],
    }),
  );
});

it('starts a judge only when its licence allows it', async () => {
  const request = play({
    [`POST /versions/${ID}/copies/compare`]: [201, {}],
  });
  start();
  const button = await screen.findByRole('button', { name: /^Compare 5 pairs/ });
  fireEvent.click(button);
  expect(sent(request, 'POST', '/copies/compare')).toBeUndefined();
  fireEvent.change(await screen.findByLabelText('Judge'), { target: { value: 'sample-teacher' } });
  await screen.findByText(/The licence allows it/);
  fireEvent.click(screen.getByLabelText(/Also compare questions in other words/));
  fireEvent.click(screen.getByRole('button', { name: /^Compare 1 pair/ }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/copies/compare')).toEqual({
      model_id: 'sample-teacher',
      alike: false,
    }),
  );
});

it('takes a decision back in a draft', async () => {
  const undo = `POST /versions/${ID}/copies/decisions/${ruling.id}/undo`;
  const request = play(
    {
      [`GET /versions/${ID}/copies/groups`]: [200, { items: [], next_cursor: null }],
      [`GET /versions/${ID}/copies/decisions`]: [200, [ruling]],
      [undo]: [200, {}],
    },
    { contradictions: 0 },
  );
  start();
  const shown = await conflict();
  expect(shown.getByText('“The travel policy counts.”')).toBeDefined();
  expect(shown.getByText('Left out')).toBeDefined();
  fireEvent.click(shown.getByRole('button', { name: 'Take back' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([it]) => it.path.endsWith('/undo'))).toBe(true),
  );
});

it('shows a frozen version without buttons that change it', async () => {
  play(
    {
      [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, state: 'frozen' } }],
      [`GET /versions/${ID}/copies/groups`]: [200, { items: [], next_cursor: null }],
      [`GET /versions/${ID}/copies/decisions`]: [200, [ruling]],
    },
    { contradictions: 0 },
  );
  start();
  const shown = await conflict();
  expect(shown.queryByRole('button', { name: 'Take back' })).toBeNull();
  expect(screen.queryByRole('button', { name: /^Merge all/ })).toBeNull();
  expect(screen.queryByText('Let a judge compare the answers')).toBeNull();
});

it('says when the last look is old', async () => {
  const check = vi.fn<() => Answer>(() => [200, copies]);
  play({ [`POST /versions/${ID}/copies/check`]: check }, { out_of_date: true });
  start();
  fireEvent.click(await screen.findByRole('button', { name: 'Look again' }));
  await waitFor(() => expect(check).toHaveBeenCalled());
});
