import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { type Answer, everything, open, playEngine } from './play-engine';
import * as saving from './save';
import { TimeLimitsScreen } from './TimeLimitsScreen';

const CLAIMS = '01900000-0000-7000-8000-000000000001';

vi.mock('./projects', () => ({
  useProjectNames: () => ({
    all: [{ id: CLAIMS, name: 'Claims' }],
    nameOf: (id: string) => (id === CLAIMS ? 'Claims' : id),
  }),
}));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const ID = '01900000-0000-7000-8000-0000000000a';
const limit = {
  id: `${ID}1`,
  kind: 'document',
  project_id: CLAIMS,
  days: 400,
  is_law: false,
  why: 'Rule 7 of our policy',
  made_by: 'Ana Diaz',
  from_at: '2026-01-01T10:00:00Z',
  until_at: null,
};
const kinds = ['document', 'dataset', 'checkpoint', 'weights', 'log', 'trace'].map((kind) => ({
  kind,
  can_end: ['document', 'dataset', 'log'].includes(kind),
  least_days: kind === 'log' ? 90 : 1,
}));
const inUse = {
  id: `${ID}2`,
  about: 'in_use',
  kind: 'dataset',
  project_id: CLAIMS,
  object_name: 'Answers, version 3',
  reason: 'It is used by run 14. “Claims 3” was trained on it and answers requests now.',
  is_open: true,
  choice: null,
  why: null,
  decided_by: null,
  decided_at: null,
};
const rules = { limits: [], kinds, questions: [], next_round_at: '2026-12-26T10:00:00Z' };
const hold = {
  id: `${ID}3`,
  kind: 'project',
  object_name: 'Claims',
  why: 'Case 12',
  made_at: '2026-12-01T10:00:00Z',
  made_by: 'Ana Diaz',
  ended_at: null,
  ended_by: null,
  ended_why: null,
  protects_until: null,
};
const deletion = {
  id: `${ID}4`,
  started_at: '2026-12-25T10:00:00Z',
  finished_at: '2026-12-25T10:01:00Z',
  items: 2,
  failed: 1,
  with_rest: 1,
  backups: '2 backups of this server can still hold it.',
  backups_until: '2027-01-23T10:00:00Z',
  digest: 'ab12',
};
const known = {
  'GET /retention': (): Answer => [200, rules],
  'GET /retention/coming': (): Answer => [200, []],
  'GET /retention/holds': (): Answer => [200, []],
  'GET /retention/deletions': (): Answer => [200, []],
};
const change = (field: HTMLElement, value: string) =>
  fireEvent.change(field, { target: { value } });

it('says that everything stays without a limit, and what nobody can delete yet', async () => {
  playEngine(known);
  open(<TimeLimitsScreen />);
  await screen.findByText('Everything stays');
  screen.getByText(/by a time limit yet: Checkpoints, Model versions, Traces\./);
  await screen.findByText('Nothing goes in this time');
  await screen.findByText('Nothing is under a hold');
  await screen.findByText('No time limit has deleted anything yet');
});

it('sets a limit, shows it, and removes it', async () => {
  let limits: unknown[] = [];
  const sent: unknown[] = [];
  playEngine({
    ...known,
    'GET /retention': () => [200, { ...rules, limits }],
    'PUT /retention/limits': (body) => {
      sent.push(JSON.parse(body ?? ''));
      limits = [limit];
      return [200, limit];
    },
    [`DELETE /retention/limits/${limit.id}`]: () => {
      limits = [{ ...limit, until_at: '2027-01-01T10:00:00Z' }];
      return [204, null];
    },
  });
  open(<TimeLimitsScreen />);
  await screen.findByText('Everything stays');
  fireEvent.click(screen.getByRole('button', { name: 'Set a time limit' }));
  const form = within(await screen.findByRole('dialog', { name: 'Set a time limit' }));
  expect(form.queryByRole('option', { name: 'Traces' })).toBeNull();
  change(form.getByLabelText('Data'), 'log');
  change(form.getByLabelText(/How long it stays/), '30');
  fireEvent.click(form.getByRole('button', { name: 'Set the limit' }));
  await form.findByText('Enter a whole number from 90 to 36,500.');
  form.getByText('Say why, in 3 letters or more.');
  expect(sent).toEqual([]);
  change(form.getByLabelText('Data'), 'document');
  change(form.getByLabelText('Project'), CLAIMS);
  change(form.getByLabelText(/How long it stays/), '400');
  change(form.getByLabelText('Why?'), ' Rule 7 of our policy ');
  fireEvent.click(form.getByRole('button', { name: 'Set the limit' }));
  await screen.findByText('400 days');
  expect(sent).toEqual([
    { kind: 'document', project_id: CLAIMS, days: 400, is_law: false, why: limit.why },
  ]);
  fireEvent.click(screen.getByRole('button', { name: 'Remove the limit for Documents, Claims' }));
  const asks = within(await screen.findByRole('alertdialog'));
  asks.getByText(/It counts for 7 more days/);
  fireEvent.click(asks.getByRole('button', { name: 'Remove' }));
  await screen.findByText(/^Until /);
  expect(screen.queryByRole('button', { name: /Remove the limit/ })).toBeNull();
});

it('lets a person decide about a dataset that a live model uses', async () => {
  let questions: unknown[] = [inUse];
  const sent: unknown[] = [];
  playEngine({
    ...known,
    'GET /retention': () => [200, { ...rules, questions }],
    [`POST /retention/questions/${inUse.id}`]: (body) => {
      sent.push(JSON.parse(body ?? ''));
      questions = [{ ...inUse, is_open: false, choice: 'keep' }];
      return [200, questions[0]];
    },
  });
  open(<TimeLimitsScreen />);
  await screen.findByText('Somebody has to decide about “Answers, version 3”.');
  screen.getByText(/answers requests now/);
  fireEvent.click(screen.getByRole('button', { name: 'Delete “Answers, version 3”' }));
  const dialog = await screen.findByRole('dialog', { name: 'Delete “Answers, version 3”' });
  within(dialog).getByText(/What needs it can stop working/);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
  fireEvent.click(screen.getByRole('button', { name: 'Keep “Answers, version 3”' }));
  const keep = within(await screen.findByRole('dialog', { name: 'Keep “Answers, version 3”' }));
  fireEvent.click(keep.getByRole('button', { name: 'Keep it' }));
  await keep.findByText('Say why, in 3 letters or more.');
  change(keep.getByLabelText('Why?'), 'Claims 3 is still needed');
  fireEvent.click(keep.getByRole('button', { name: 'Keep it' }));
  await waitFor(() => expect(screen.queryByText(/Somebody has to decide/)).toBeNull());
  expect(sent).toEqual([{ choice: 'keep', why: 'Claims 3 is still needed' }]);
});

it('shows what goes next, and what stays because of a hold or a decision', async () => {
  const item = { since: '2026-01-01T10:00:00Z', on: '2026-12-27T10:00:00Z' };
  const items = [
    { ...item, id: 'a', name: 'Letter 1.pdf', is_held: false, question_id: null },
    { ...item, id: 'b', name: 'Letter 2.pdf', is_held: true, question_id: null },
    { ...item, id: 'c', name: 'Letter 3.pdf', is_held: false, question_id: inUse.id },
  ];
  const group = { kind: 'document', project_id: CLAIMS, project_name: 'Claims', rule: '' };
  const request = playEngine({
    ...known,
    'GET /retention/coming': () => [200, [{ ...group, items, there_are_more: true }]],
  });
  open(<TimeLimitsScreen />);
  const table = await screen.findByRole('grid', { name: 'What goes next' });
  const states = ['Is deleted', 'Stays, legal hold', 'Stays, a person decides'];
  for (const [at, state] of states.entries()) {
    const row = within(table)
      .getByText(`Letter ${at + 1}.pdf`)
      .closest('[role="row"]');
    within(row as HTMLElement).getByText(state);
  }
  screen.getByText(/There are more documents in Claims\. This list shows the first 3\./);
  change(screen.getByLabelText('Show'), '90');
  await waitFor(() =>
    expect(request.mock.calls.some(([asked]) => asked.path.endsWith('coming?days=90'))).toBe(true),
  );
});

it('puts a document under a hold, and ends the hold', async () => {
  let holds: unknown[] = [];
  const sent: unknown[] = [];
  const document = { ...hold, kind: 'document', object_name: 'Letter 1.pdf' };
  playEngine({
    ...known,
    'GET /retention/holds': () => [200, holds],
    'GET /retention/documents': () => [200, [{ id: `${ID}5`, path: 'Letters/Letter 1.pdf' }]],
    'POST /retention/holds': (body) => {
      sent.push(JSON.parse(body ?? ''));
      holds = [document];
      return [201, document];
    },
    [`POST /retention/holds/${hold.id}/end`]: (body) => {
      sent.push(JSON.parse(body ?? ''));
      holds = [{ ...document, ended_at: hold.made_at, protects_until: '2099-01-01T10:00:00Z' }];
      return [200, holds[0]];
    },
  });
  open(<TimeLimitsScreen />);
  await screen.findByText('Nothing is under a hold');
  fireEvent.click(screen.getByRole('button', { name: 'Add a legal hold' }));
  const form = within(await screen.findByRole('dialog', { name: 'Add a legal hold' }));
  expect(form.queryByRole('option', { name: 'A person' })).toBeNull();
  change(form.getByLabelText('On what?'), 'document');
  fireEvent.click(form.getByRole('button', { name: 'Add the hold' }));
  await form.findByText('Choose the project.');
  change(form.getByLabelText('Project'), CLAIMS);
  await form.findByRole('option', { name: 'Letters/Letter 1.pdf' });
  change(form.getByLabelText('Document'), `${ID}5`);
  change(form.getByLabelText('Why?'), 'Case 12');
  fireEvent.click(form.getByRole('button', { name: 'Add the hold' }));
  await screen.findByText('Protects');
  expect(sent).toEqual([{ kind: 'document', object_id: `${ID}5`, why: 'Case 12' }]);

  fireEvent.click(screen.getByRole('button', { name: 'End the hold on Letter 1.pdf' }));
  const end = within(
    await screen.findByRole('dialog', { name: 'End the hold on “Letter 1.pdf”?' }),
  );
  end.getByText(/It still protects for 7 days, and an alert goes out/);
  change(end.getByLabelText('Why does it end?'), 'The case is over');
  fireEvent.click(end.getByRole('button', { name: 'End the hold' }));
  await screen.findByText(/^Ended, protects until/);
  expect(sent[1]).toEqual({ why: 'The case is over' });
});

it('offers people only where people sign in', async () => {
  playEngine({
    ...known,
    'GET /my-rights': () => [200, { ...everything, people_sign_in: true }],
    'GET /people': () => [
      200,
      { people: [{ id: `${ID}6`, name: 'Ben Osei' }], waiting: [], there_are_more: false },
    ],
  });
  open(<TimeLimitsScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a legal hold' }));
  const form = within(await screen.findByRole('dialog', { name: 'Add a legal hold' }));
  change(form.getByLabelText('On what?'), 'person');
  await form.findByRole('option', { name: 'Ben Osei' });
  expect(form.queryByLabelText('Project')).toBeNull();
});

it('shows a certificate and saves it', async () => {
  const save = vi.spyOn(saving, 'save').mockImplementation(() => undefined);
  const item = { position: 1, kind: 'document', id: 'a', name: 'Letter 1.pdf', decided: null };
  const items = [
    {
      ...item,
      rule: 'Documents of this project: 400 days. Rule 7.',
      state: 'deleted',
      at: deletion.started_at,
      left: ['2 rows in version 1 of the dataset “Answers”.'],
      problem: null,
    },
    {
      ...item,
      position: 2,
      name: 'Letter 2.pdf',
      rule: 'Documents of this project: 400 days. Rule 7.',
      state: 'failed',
      at: deletion.started_at,
      left: [],
      problem: 'The disk is full.',
    },
  ];
  playEngine({
    ...known,
    'GET /retention/deletions': () => [200, [deletion]],
    [`GET /retention/deletions/${deletion.id}`]: () => [200, items],
    [`GET /retention/deletions/${deletion.id}/certificate`]: () => [200, { certificate: 'x' }],
  });
  open(<TimeLimitsScreen />);
  await screen.findByText('1 could not be deleted');
  fireEvent.click(screen.getByRole('button', { name: /^Open the certificate of/ }));
  const dialog = within(await screen.findByRole('dialog', { name: /^Certificate of/ }));
  dialog.getByText('2 backups of this server can still hold it.');
  dialog.getByText('ab12');
  await dialog.findByText('2 rows in version 1 of the dataset “Answers”.');
  dialog.getByText('Not deleted. The disk is full.');
  fireEvent.click(dialog.getByRole('button', { name: 'Save the certificate' }));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0]).toEqual([`deletion-${deletion.id}.jsonl`, '{"certificate":"x"}']);
});
