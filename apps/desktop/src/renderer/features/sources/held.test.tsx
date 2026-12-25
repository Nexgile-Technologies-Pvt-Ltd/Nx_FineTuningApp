import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { saveFile } from '../../app/save-file';
import { HeldScreen } from './HeldScreen';
import { HeldNotice, HoldingCard } from './HoldingCard';
import type { Holding } from './held';
import { list, play } from './testing';

vi.mock('../../app/save-file', () => ({ saveFile: vi.fn(async () => true) }));

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const AS_OF = '2026-03-02T08:00:00Z';

const batch = {
  source_id: 'source-1',
  source_name: 'Sample site',
  sync_id: 'sync-1',
  started_at: AS_OF,
  waiting: 250,
  replaces: 4,
  reasons: [
    { code: 'unknown_author', title: 'From somebody who is not approved', count: 250 },
    { code: 'many_changes', title: 'Many changes at once', count: 230 },
  ],
  people: [{ name: 'Sam Doe', count: 250, is_approved: false }],
  people_count: 1,
  types: [
    { label: 'PDF', count: 200, is_known: false },
    { label: 'Word', count: 50, is_known: true },
  ],
  activity: {
    is_first: false,
    brought: 250,
    held: 250,
    limit: 45,
    checks_volume: true,
    usual: 15,
    busiest: 40,
    days: 12,
    last_day: 3,
    documents: 900,
    people: [],
    people_count: 1,
    types: [],
  },
};
const second = {
  ...batch,
  sync_id: 'sync-0',
  waiting: 1,
  source_name: 'Old share',
  activity: null,
};

const held = (id: string, more = {}) => ({
  id,
  document_id: `document-${id}`,
  source_id: 'source-1',
  sync_id: 'sync-1',
  name: `${id}.pdf`,
  path: `Claims/${id}.pdf`,
  url: null,
  version: 1,
  previous_version: null,
  media_type: 'application/pdf',
  type_label: 'PDF',
  size_bytes: 2048,
  modified_at: AS_OF,
  changed_by: 'Sam Doe',
  reasons: [
    {
      code: 'unknown_author',
      title: 'From somebody who is not approved',
      message: 'Sam Doe made this version, and is not on the list of approved people.',
    },
  ],
  share_left: null,
  has_text: false,
  state: 'held',
  held_at: AS_OF,
  can_decide: true,
  decided_at: null,
  decided_by: null,
  decision_reason: null,
  ...more,
});

function open(answers: Parameters<typeof play>[0] = {}) {
  const engine = play({
    'GET /held': () => [200, { waiting: 251, batches: [batch, second], as_of: AS_OF }],
    'GET /held/documents': () => [
      200,
      list(held('one'), held('two', { version: 3, previous_version: 2, share_left: 0.05 })),
    ],
    'POST /held/decisions': () => [200, { done: 250, not_done: 0, job_id: 'job-1' }],
    ...answers,
  });
  render(
    <MemoryRouter>
      <HeldScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  return engine;
}

beforeEach(() => {
  // jsdom has no dialogs yet.
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  // The table draws only the rows that fit.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.nx = undefined;
});

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const value = (label: string) => screen.getAllByText(label)[0]?.nextElementSibling?.textContent;

it('shows each batch beside a normal day', async () => {
  open();
  await screen.findByText('250 documents of “Sample site”');
  expect(value('This sync')).toBe('250 new or changed, 250 held back');
  expect(value('A usual day with changes')).toBe('15 documents');
  expect(value('The busiest day in 90 days')).toBe('40 documents. Something changed on 12 days');
  expect(value('Limit for 24 hours')).toBe('45 documents');
  expect(value('Changed by')).toBe('Sam Doe (250, not approved)');
  expect(value('Types')).toBe('PDF (200, new here), Word (50)');
  expect(screen.getAllByText('Many changes at once: 230 documents').length).toBe(2);
  // Only the newest batch shows its documents at first.
  await screen.findByText('one.pdf');
  expect(screen.getAllByRole('button', { name: 'Show the documents' }).length).toBe(1);
});

it('releases a whole batch with a reason, and approves the people if asked', async () => {
  const { calls } = open();
  await screen.findByText('one.pdf');
  press('Release all 250 documents of “Sample site”');
  const submit = () => press('Release all 250 documents');
  submit();
  await screen.findByText('Write in a few words why you decide this.');
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'New colleague' } });
  fireEvent.click(screen.getByLabelText('Approve the people who changed these files'));
  submit();
  await screen.findByText('250 documents released.');
  expect(calls.find(({ call }) => call === 'POST /held/decisions')?.body).toEqual({
    project_id: PROJECT,
    sync_id: 'sync-1',
    action: 'release',
    reason: 'New colleague',
    as_of: AS_OF,
    held_ids: [],
    approve_people: true,
    approve_types: false,
  });
});

it('rejects the documents that were chosen, and says what changed meanwhile', async () => {
  const { calls } = open({
    'POST /held/decisions': () => [200, { done: 0, not_done: 1, job_id: null }],
  });
  await screen.findByText('one.pdf');
  fireEvent.click(screen.getAllByRole('checkbox')[0] as HTMLElement);
  press('Reject 1 document that you chose');
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Not ours' } });
  press('Reject 1 document');
  await screen.findByText(
    '0 documents rejected. 1 document changed after you had looked, so nothing was decided about it.',
  );
  expect(calls.find(({ call }) => call === 'POST /held/decisions')?.body).toMatchObject({
    action: 'reject',
    held_ids: ['one'],
  });
});

it('shows what a person needs to judge one document', async () => {
  open({
    'GET /documents/document-two/pages/1/image': () => [204, null],
    'GET /documents/document-two/original': () => [200, 'data'],
  });
  fireEvent.click(await screen.findByText('two.pdf'));
  const panel = within(await screen.findByRole('dialog', { name: 'two.pdf' }));
  panel.getByText('Sam Doe made this version, and is not on the list of approved people.');
  expect(panel.getByRole('link', { name: 'Version 2' }).getAttribute('href')).toBe(
    `/sources/documents/document-two?project=${PROJECT}&version=2`,
  );
  expect(panel.getByText('Earlier text that is left').nextElementSibling?.textContent).toBe('5%');
  await panel.findByText('The app cannot show a picture of this file. Save it to look at it.');
  fireEvent.click(panel.getByRole('button', { name: 'Save the file to look at it' }));
  await waitFor(() => expect(saveFile).toHaveBeenCalledWith('two.pdf', expect.anything()));
  panel.getByRole('button', { name: 'Release 1 document “two.pdf”' });
});

it('keeps what was decided, and lets a person change their mind', async () => {
  const { calls } = open({
    'GET /held': () => [200, { waiting: 0, batches: [], as_of: AS_OF }],
    'GET /held/documents': () => [
      200,
      list(
        held('one', {
          state: 'rejected',
          decided_at: AS_OF,
          decided_by: 'Ana Novak',
          decision_reason: 'Not ours',
        }),
      ),
    ],
  });
  await screen.findByText('Nothing is held back');
  fireEvent.click(screen.getByRole('tab', { name: /Decided/ }));
  fireEvent.click(await screen.findByText('Not ours'));
  expect(calls.find(({ call }) => call === 'GET /held/documents')?.query.get('decided')).toBe(
    'true',
  );
  const panel = within(await screen.findByRole('dialog', { name: 'one.pdf' }));
  panel.getByRole('button', { name: 'Release 1 document “one.pdf”' });
});

// The rules of a source

const holding: Holding = {
  check_people: null,
  is_checking_people: true,
  people: [{ key: 'ana', name: 'Ana Novak' }],
  other_people: [{ key: 'sam', name: 'Sam Doe' }],
  check_types: true,
  types: [{ media_type: 'application/pdf', label: 'PDF' }],
  other_types: [],
  check_volume: true,
  volume_limit: null,
  limit_now: 45,
  check_rewrites: true,
  least_left: 0.2,
  is_first: false,
  documents: 900,
  usual: 15,
  busiest: 40,
  days: 12,
};
const source = { id: 'source-1', project_id: PROJECT, held: 3, last_sync: null } as never;

function card(now: Holding = holding, answer: [number, unknown] = [200, now]) {
  const engine = play({
    'GET /connections/source-1/holding': () => [200, now],
    'PATCH /connections/source-1/holding': () => answer,
  });
  render(
    <MemoryRouter>
      <HeldNotice source={source} />
      <HoldingCard source={source} />
    </MemoryRouter>,
  );
  const sent = () => engine.calls.filter(({ call }) => call.startsWith('PATCH')).at(-1)?.body;
  return { ...engine, sent };
}

it('says what is unusual at a source, and changes the limit', async () => {
  const { sent } = card();
  screen.getByText('3 documents of this source are held back, because the change is unusual.');
  await screen.findByText('More than 45 documents in 24 hours, set by the app');
  expect(value('A usual day with changes')).toBe('15 documents. The busiest of 12 days had 40');
  press('Change the limits');
  fireEvent.change(screen.getByLabelText('Many changes at once'), { target: { value: 'own' } });
  const limit = screen.getByLabelText(/^New and changed documents/);
  fireEvent.change(limit, { target: { value: '1.5' } });
  press('Save the limits');
  await screen.findByText('Write a whole number, for example 50.');
  fireEvent.change(limit, { target: { value: '60' } });
  press('Save the limits');
  await waitFor(() =>
    expect(sent()).toEqual({
      check_people: null,
      check_types: true,
      check_volume: true,
      volume_limit: 60,
      check_rewrites: true,
    }),
  );
});

it('approves people and takes them off', async () => {
  const { sent } = card();
  await screen.findByText('1 person');
  press('Show the people');
  press('Approve: Sam Doe');
  await waitFor(() => expect(sent()).toEqual({ add_people: [{ key: 'sam', name: 'Sam Doe' }] }));
  press('Take off: Ana Novak');
  await waitFor(() => expect(sent()).toEqual({ remove_people: ['ana'] }));
});

it('says so when the change was refused', async () => {
  card(holding, [
    403,
    {
      type: 'about:blank',
      title: 'Not allowed',
      status: 403,
      code: 'security.not_allowed',
      detail: 'You may not do this.',
      next_step: 'Ask an administrator.',
    },
  ]);
  await screen.findByText('1 person');
  press('Show the types');
  press('Take off: PDF');
  await screen.findByText(/You may not do this\./);
});

it('says that the first sync has nothing to compare with', async () => {
  card({ ...holding, is_first: true, days: 0, is_checking_people: false, people: [], types: [] });
  await screen.findByText('The app does not know yet what is normal here.');
  expect(value('A usual day with changes')).toBe('Not known yet');
  screen.getByText(/this source has not said who changes its files/);
});
