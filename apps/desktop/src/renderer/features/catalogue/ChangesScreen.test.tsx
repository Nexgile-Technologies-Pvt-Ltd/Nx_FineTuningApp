import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it } from 'vitest';
import { ChangesNotice } from './ChangesNotice';
import { ChangesScreen } from './ChangesScreen';
import { type Answers, playEngine } from './playEngine';

// Every model, name and date in this file is made up.
function licence(name: string, kind: string, version: string) {
  return {
    name,
    licence_class: kind,
    version,
    url: `https://licences.example/${version}`,
    read_on: '2027-01-10',
    summary: `Sample summary of ${name}.`,
    conditions: [],
  };
}

const item = {
  id: 'item-1',
  kind: 'line',
  subject_id: 'line-1',
  subject_name: 'Sample line',
  line_id: 'line-1',
  project_id: 'project-1',
  model_id: 'sample-open',
  model_name: 'Sample Open 8B',
  purpose: 'base',
  terms_version: null,
  before: 'allowed',
  after: 'unknown_terms',
  last_used_at: null,
  state: 'open',
  decided_by: null,
  decided_at: null,
  reason: null,
  replacement_name: null,
};
const dataset = {
  ...item,
  id: 'item-2',
  kind: 'dataset',
  subject_id: 'dataset-version-1',
  subject_name: 'Sample questions, version 1',
  purpose: 'teacher',
  terms_version: 'effective 2026-01-01',
};
const change = {
  id: 'change-1',
  kind: 'terms',
  model_names: ['Sample Open 8B'],
  before: {
    licences: [licence('Sample-1.0', 'permissive', '1.0')],
    retires_on: null,
    source_url: null,
  },
  after: {
    licences: [licence('Sample Restricted', 'restricted', '2.0')],
    retires_on: null,
    source_url: null,
  },
  direction: 'stricter',
  is_warning: true,
  takes_back: null,
  found_at: '2027-01-11T09:00:00Z',
  items: [item, dataset],
};
const list = {
  released_on: '2027-01-11',
  edition: 1,
  source: 'file',
  taken_at: '2027-01-11T09:00:00Z',
  taken_by: 'Sample Admin',
};
const page = {
  in_use: list,
  is_old: false,
  lists: [list, { ...list, released_on: '2026-12-25', source: 'app' }],
  address: null,
  open_count: 2,
  soon: [
    {
      model_id: 'sample-hosted',
      model_name: 'Sample Hosted',
      retires_on: '2027-03-01',
      source_url: 'https://provider.example/deprecations',
      line_names: ['Sample line'],
    },
  ],
  changes: [change],
};

afterEach(() => {
  cleanup();
  window.nx = undefined as never;
});

function show(answers: Answers, element = <ChangesScreen />) {
  playEngine({ 'GET /updates': () => [200, page], ...answers });
  render(<MemoryRouter>{element}</MemoryRouter>);
}

/** Opens the question about one of the things that a change is about. */
async function decideAbout(name: string) {
  fireEvent.click(await screen.findByRole('button', { name: `Decide about “${name}”` }));
  return within(await screen.findByRole('dialog', { hidden: true }));
}

it('shows what changed, whom it is about and what ends soon', async () => {
  show({});
  const card = within(
    await screen.findByRole('region', { name: 'Sample Open 8B: licence and terms' }),
  );
  card.getByText('Warning, stricter than before');
  card.getByText('Sample-1.0');
  card.getByText('Sample Restricted, limits training on its output');
  expect(card.getByRole('link', { name: 'Sample line' }).getAttribute('href')).toBe(
    '/projects/lines/line-1',
  );
  card.getByText(/Its rows keep the terms of version effective 2026-01-01/);
  expect(card.getAllByText('Waits for a decision')).toHaveLength(2);
  const soon = within(screen.getByRole('region', { name: 'Switched off soon' }));
  soon.getByText('Sample line');
  expect(soon.getByRole('link', { name: 'Mar 1, 2027' }).getAttribute('href')).toBe(
    'https://provider.example/deprecations',
  );
  screen.getByText(/It is not legal advice/);
});

it('keeps the reason when a change is accepted', async () => {
  const sent: unknown[] = [];
  show({
    'POST /updates/items/item-1/accept': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [200, { ...item, state: 'accepted' }];
    },
  });
  const inside = await decideAbout('Sample line');
  fireEvent.click(inside.getByLabelText(/^Go on as before/));
  fireEvent.click(inside.getByRole('button', { name: 'Accept the change', hidden: true }));
  await inside.findByText('Write one sentence that says why.');
  expect(sent).toHaveLength(0);
  fireEvent.change(inside.getByLabelText('Reason'), { target: { value: 'Our contract.' } });
  fireEvent.click(inside.getByRole('button', { name: 'Accept the change', hidden: true }));
  await waitFor(() => expect(sent).toEqual([{ reason: 'Our contract.', decided_by: '' }]));
});

it('asks for the name of whoever judged the rows of a dataset', async () => {
  show({});
  const inside = await decideAbout('Sample questions, version 1');
  expect(inside.queryByLabelText(/^Use another model/)).toBeNull();
  fireEvent.click(inside.getByLabelText(/^Go on as before/));
  fireEvent.click(inside.getByRole('button', { name: 'Accept the change', hidden: true }));
  await inside.findByText('Enter the name of the person who decided.');
});

it('says why a change stays open after another check', async () => {
  show({
    'POST /updates/items/item-1/check': () => [
      409,
      {
        code: 'catalogue.change_still_open',
        detail: 'The terms of Sample Open 8B are not known.',
        next_step: 'Choose another model.',
      },
    ],
  });
  const inside = await decideAbout('Sample line');
  fireEvent.click(inside.getByRole('button', { name: 'Check again', hidden: true }));
  await inside.findByText('The terms of Sample Open 8B are not known.');
});

it('notes which model takes over', async () => {
  const sent: unknown[] = [];
  const other = { id: 'sample-other', name: 'Sample Other 4B' };
  show({
    'GET /models': () => [200, { items: [other], released_on: '2027-01-11', blocked_count: 0 }],
    'POST /updates/items/item-1/replace': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [200, { ...item, state: 'replace', replacement_name: other.name }];
    },
  });
  const inside = await decideAbout('Sample line');
  fireEvent.click(inside.getByLabelText(/^Use another model/));
  await inside.findByRole('option', { name: 'Sample Other 4B', hidden: true });
  fireEvent.change(inside.getByLabelText('Other model'), { target: { value: 'sample-other' } });
  fireEvent.click(inside.getByRole('button', { name: 'Save the decision', hidden: true }));
  await waitFor(() => expect(sent).toEqual([{ replacement_id: 'sample-other', reason: '' }]));
});

it('takes a list from a file, and says what it brings', async () => {
  const sent: Record<string, string>[] = [];
  const taken = { is_new: true, released_on: '2027-02-01', change_count: 1, warning_count: 0 };
  show({
    'POST /updates': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [200, { ...taken, unknown_models: ['Sample New 9B'] }];
    },
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Take a list from a file' }));
  await screen.findByRole('dialog', { hidden: true });
  const input = document.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error('There is no place for a file.');
  fireEvent.change(input, { target: { files: [new File(['Sample'], 'models.json')] } });
  await screen.findByText('The list from Feb 1, 2027 is in use. It brings 1 change.');
  screen.getByText(/1 model that a new version of the app brings: Sample New 9B/);
  expect(sent).toEqual([{ content_base64: btoa('Sample') }]);
});

it('says that a list is old and that the app does not look by itself', async () => {
  show({
    'GET /updates': () => [200, { ...page, is_old: true, changes: [], soon: [], open_count: 0 }],
  });
  await screen.findByText('This list is more than 90 days old');
  screen.getByText(/The app does not look for newer lists by itself/);
  screen.getByText('Nothing has changed yet');
  screen.getByText('No model on the list is switched off within 90 days.');
});

it('shows since when the address brings nothing', async () => {
  const address = {
    url: 'https://lists.example/models.json',
    looked_at: '2027-01-12T09:00:00Z',
    problem: 'lists.example does not answer.',
  };
  const answers = { address: false };
  show({
    'GET /updates': () => [200, { ...page, address: answers.address ? null : address }],
    'DELETE /updates/address': () => {
      answers.address = true;
      return [204, null];
    },
  });
  await screen.findByText('The last look brought nothing');
  fireEvent.click(screen.getByRole('button', { name: 'Stop looking' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  fireEvent.click(dialog.getByRole('button', { name: 'Stop looking', hidden: true }));
  await screen.findByText(/no address is saved/);
});

it('marks both steps when a change was taken back', async () => {
  const back = {
    ...change,
    id: 'change-2',
    before: change.after,
    after: change.before,
    direction: 'more_open',
    is_warning: false,
    takes_back: 'change-1',
    found_at: '2027-01-15T09:00:00Z',
    items: [{ ...item, id: 'item-3', state: 'noted' }],
  };
  const first = { ...change, items: [{ ...item, state: 'taken_back' }] };
  show({ 'GET /updates': () => [200, { ...page, open_count: 0, changes: [back, first] }] });
  await screen.findByText(/This takes back the change of Jan 11, 2027/);
  screen.getByText(/This change was taken back on Jan 15, 2027/);
  screen.getByText('Note, more open than before');
  expect(screen.queryByRole('button', { name: /Decide about/ })).toBeNull();
});

it('tells the list of models what waits for a decision', async () => {
  show({}, <ChangesNotice />);
  await screen.findByText(/2 decisions wait for you/);
  screen.getByRole('button', { name: 'Show the changes' });
});
