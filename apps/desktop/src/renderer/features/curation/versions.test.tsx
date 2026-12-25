import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, show } from './testing';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const URL = `${API}/versions`;
const NEW = '01900000-0000-7000-8000-000000000022';
const tab = new URLSearchParams({ project: PROJECT, tab: 'versions' });

const overview = {
  report: { finished_at: AT, documents: 40, held: 1, not_readable: 0 },
  not_read: 3,
  families: 1,
  to_confirm: 1,
  to_answer: 0,
  retired: 0,
  retire_later: 0,
  datasets: [],
  run: null,
};
const facts = {
  effective_from: '2024-01-01',
  date_said_by: 'document',
  date_quotes: ['Effective from 1 January 2024'],
  version: '1',
  version_said_by: 'document',
  version_quote: 'v1',
  areas: ['Germany'],
  areas_said_by: 'person',
  area_quotes: [],
};
const old = {
  document_id: ID,
  name: 'SAMPLE rules v1.pdf',
  path: 'rules/SAMPLE rules v1.pdf',
  source_name: 'Sample folder',
  state: 'replaced',
  facts,
  questions: [],
  successor_id: NEW,
  successor_name: 'SAMPLE rules v2.pdf',
  replaced_from: '2025-06-01',
  successor_is_gone: false,
  changed_since: false,
  partly_replaced_by: [],
  elsewhere: [],
  history: [],
  datasets: [{ dataset_version_id: ID, name: 'SAMPLE claims v3', chunks: 12 }],
};
const newer = {
  ...old,
  document_id: NEW,
  name: 'SAMPLE rules v2.pdf',
  state: 'in_force',
  facts: { ...facts, effective_from: '2025-06-01', date_quotes: ['Effective from 1 June 2025'] },
  successor_id: null,
  successor_name: null,
  replaced_from: null,
  datasets: [],
};
const family = {
  id: ID,
  title: 'SAMPLE rules v2.pdf',
  documents: [old, newer],
  to_confirm: 1,
  to_answer: 0,
};
const decision = {
  id: ID,
  kind: 'retired',
  owner_name: 'SAMPLE Olga Owner',
  entered_by: 'Local user',
  decided_at: AT,
  reason: '',
  retired_from: '2025-06-01',
  successor_id: NEW,
  successor_name: 'SAMPLE rules v2.pdf',
  document_facts: facts,
  successor_facts: newer.facts,
};

function play(one: object, more: Record<string, unknown> = {}) {
  return playEngine({
    [`GET ${URL}`]: overview,
    [`GET ${URL}/families`]: { items: [{ ...family, ...one }], next_cursor: null },
    [`GET ${URL}/families/${ID}`]: { ...family, ...one },
    ...more,
  });
}

async function open() {
  show(<CurationScreen projectId={PROJECT} params={{}} query={tab} />);
  const table = await screen.findByRole('grid', { name: 'Documents in several versions' });
  fireEvent.click(await within(table).findByText('SAMPLE rules v2.pdf'));
  return screen.findByRole('list', { name: 'Versions, the oldest first' });
}

describe('Old versions', () => {
  it('says that looking retires nothing, and starts it', async () => {
    const run = {
      id: ID,
      project_id: PROJECT,
      kind: 'versions',
      state: 'running',
      done: 0,
      total: 0,
      result: {},
      error: null,
      error_next_step: null,
      created_at: AT,
      finished_at: null,
    };
    const sent = playEngine({
      [`GET ${URL}`]: { ...overview, report: null, families: 0 },
      [`POST ${URL}/runs`]: run,
      [`GET ${API}/runs/${ID}`]: run,
    });
    show(<CurationScreen projectId={PROJECT} params={{}} query={tab} />);
    expect(await screen.findByText(/Looking retires nothing/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Look for old versions' }));
    expect(await screen.findByText('Making a list of the documents')).toBeTruthy();
    expect(sent.find((row) => row.call === `POST ${URL}/runs`)?.body).toEqual({
      project_id: PROJECT,
    });
  });

  it('shows the evidence and retires only with the name of the owner', async () => {
    const sent = play({}, { [`POST ${URL}/documents/${ID}/retire`]: null });
    const list = await open();
    expect(screen.getByText(/3 documents are new or changed/)).toBeTruthy();
    expect(within(list).getByText('Replaced, to confirm')).toBeTruthy();
    expect(within(list).getByText(/read from “Effective from 1 January 2024”/)).toBeTruthy();
    expect(within(list).getAllByText('Germany (a person said so)')).toHaveLength(2);
    expect(within(list).getByText(/comes later and covers the same area/)).toBeTruthy();
    expect(within(list).getByText(/SAMPLE claims v3 \(12 passages\)/)).toBeTruthy();

    fireEvent.click(within(list).getByRole('button', { name: 'Retire SAMPLE rules v1.pdf' }));
    fireEvent.click(within(list).getByRole('button', { name: 'Retire' }));
    expect(await within(list).findByText('Enter the name of the owner.')).toBeTruthy();
    expect(sent.some((row) => row.call.startsWith('POST'))).toBe(false);
    fireEvent.change(within(list).getByLabelText('Owner of the document'), {
      target: { value: 'SAMPLE Olga Owner' },
    });
    fireEvent.click(within(list).getByRole('button', { name: 'Retire' }));
    await waitFor(() =>
      expect(sent.find((row) => row.call.endsWith('/retire'))?.body).toEqual({
        project_id: PROJECT,
        successor_id: NEW,
        retired_from: '2025-06-01',
        owner_name: 'SAMPLE Olga Owner',
      }),
    );
    // The family stays open and shows what holds now.
    await waitFor(() =>
      expect(sent.some((row) => row.call === `GET ${URL}/families/${ID}`)).toBe(true),
    );
  });

  it('asks for a date and sends the answer', async () => {
    const question = {
      question: 'date_unclear',
      text: 'From when does it apply? The date can be read in more than one way.',
    };
    const asks = {
      ...old,
      state: 'ask',
      facts: {
        ...facts,
        effective_from: null,
        date_said_by: null,
        date_quotes: ['Valid from 03/04/2026'],
      },
      questions: [question],
      successor_id: null,
      replaced_from: null,
    };
    const sent = play({ documents: [asks, newer] }, { [`PUT ${URL}/documents/${ID}/facts`]: null });
    const list = await open();
    expect(within(list).getByText(question.text)).toBeTruthy();
    expect(within(list).getByText('Not known (read from “Valid from 03/04/2026”)')).toBeTruthy();
    fireEvent.click(
      within(list).getByRole('button', { name: 'Change date or area: SAMPLE rules v1.pdf' }),
    );
    fireEvent.change(within(list).getByLabelText(/Applies from/), {
      target: { value: '2026-04-03' },
    });
    fireEvent.change(within(list).getByLabelText(/Area/), {
      target: { value: 'Germany, Austria' },
    });
    fireEvent.click(within(list).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(sent.find((row) => row.call.startsWith('PUT'))?.body).toEqual({
        project_id: PROJECT,
        effective_from: '2026-04-03',
        version: null,
        areas: ['Germany', ' Austria'],
      }),
    );
  });

  it('brings a retired document back only with a reason', async () => {
    const retired = { ...old, state: 'retired', history: [decision], successor_is_gone: true };
    const sent = play(
      { documents: [retired, newer] },
      { [`POST ${URL}/documents/${ID}/bring-back`]: null },
    );
    const list = await open();
    expect(within(list).getByText(/is not used any more/)).toBeTruthy();
    expect(
      within(list).getByText(/Confirmed by SAMPLE Olga Owner.*entered by Local user/),
    ).toBeTruthy();
    fireEvent.click(within(list).getByRole('button', { name: 'Bring back SAMPLE rules v1.pdf' }));
    fireEvent.change(within(list).getByLabelText('Owner of the document'), {
      target: { value: 'SAMPLE Olga Owner' },
    });
    fireEvent.click(within(list).getByRole('button', { name: 'Bring back' }));
    expect(await within(list).findByText('Write why this old version is needed.')).toBeTruthy();
    fireEvent.change(within(list).getByLabelText('Reason'), { target: { value: 'Old cases' } });
    fireEvent.click(within(list).getByRole('button', { name: 'Bring back' }));
    await waitFor(() =>
      expect(sent.find((row) => row.call.endsWith('/bring-back'))?.body).toEqual({
        project_id: PROJECT,
        owner_name: 'SAMPLE Olga Owner',
        reason: 'Old cases',
      }),
    );
  });

  it('lists the datasets that used a retired document', async () => {
    play(
      {},
      {
        [`GET ${URL}`]: {
          ...overview,
          datasets: [
            {
              dataset_version_id: ID,
              name: 'SAMPLE claims v3',
              documents: ['SAMPLE rules v1.pdf'],
              chunks: 12,
            },
          ],
        },
      },
    );
    show(<CurationScreen projectId={PROJECT} params={{}} query={tab} />);
    expect(await screen.findByText('Datasets with retired documents')).toBeTruthy();
    expect(screen.getByText(/: 12 passages from SAMPLE rules v1.pdf/)).toBeTruthy();
  });

  it('connects two documents whose names differ', async () => {
    const documents = [
      { id: ID, name: 'Trips.pdf', path: 'a/Trips.pdf' },
      { id: NEW, name: 'Travel.pdf', path: 'b/Travel.pdf' },
    ];
    const sent = play(
      {},
      {
        'GET /api/v1/sources/documents': { items: documents, next_cursor: null },
        [`POST ${URL}/links`]: null,
      },
    );
    show(<CurationScreen projectId={PROJECT} params={{}} query={tab} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Connect two documents' }));
    const one = await screen.findByRole('group', { name: 'One version' });
    const two = await screen.findByRole('group', { name: 'Another version' });
    fireEvent.click(within(one).getByRole('radio', { name: 'Trips.pdf' }));
    fireEvent.click(within(two).getByRole('radio', { name: 'Travel.pdf' }));
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() =>
      expect(sent.find((row) => row.call === `POST ${URL}/links`)?.body).toEqual({
        project_id: PROJECT,
        one_id: ID,
        two_id: NEW,
      }),
    );
  });
});
