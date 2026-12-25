import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, sayJobChanged, show } from './testing';

const URL = `${API}/map`;
const TERM = '01900000-0000-7000-8000-000000000051';
const LINK = '01900000-0000-7000-8000-000000000052';
const BACK = '01900000-0000-7000-8000-000000000053';
const CHUNK = '01900000-0000-7000-8000-000000000054';
const RUN = '01900000-0000-7000-8000-000000000055';
const tab = new URLSearchParams({ project: PROJECT, tab: 'map' });

const overview = {
  settings: { model_id: 'qwen', passages: 200 },
  plan: { chunks: 40, passages: 40, documents: 3, questions: 80 },
  counts: [
    { kind: 'term', state: 'draft', count: 2 },
    { kind: 'link', state: 'draft', count: 1 },
    { kind: 'term', state: 'confirmed', count: 1 },
  ],
  not_found: 5,
  changed: 1,
  not_looked: 0,
  draft_run: null,
  look_run: null,
};
const models = [
  { id: 'qwen', name: 'SAMPLE small model', allowed: true, reason: '', next_step: null },
];
const claim = {
  id: ID,
  kind: 'term',
  state: 'confirmed',
  text: 'claim',
  term: null,
  link_kind: null,
  target: null,
  definition: 'A request to be paid',
  language: null,
  role: null,
  identifier: 'https://terms.example.com/claim',
  origin: 'file',
  source_name: 'SAMPLE terms.ttl',
  reason: null,
  confidence: null,
  found: 0,
  asked: 0,
  chunks: 12,
  same_name: false,
  decided_by: 'Sample Person',
  decided_at: AT,
};
const dental = {
  ...claim,
  id: TERM,
  state: 'draft',
  text: 'dental claim',
  definition: 'A claim for the work of a dentist',
  identifier: null,
  origin: 'model',
  source_name: 'SAMPLE small model',
  confidence: 0.4,
  found: 1,
  asked: 3,
  chunks: 3,
  same_name: true,
  decided_by: null,
  decided_at: null,
};
const link = {
  ...dental,
  id: LINK,
  kind: 'link',
  text: '',
  definition: '',
  term: { id: TERM, text: 'dental claim', state: 'draft' },
  link_kind: 'is_a',
  target: { id: ID, text: 'claim', state: 'confirmed' },
  same_name: false,
};
const back = {
  ...link,
  id: BACK,
  term: link.target,
  target: link.term,
  reason: 'passage_changed',
};
const passage = {
  chunk_id: CHUNK,
  document_id: ID,
  document_name: 'SAMPLE guide.pdf',
  quote: 'A dental claim is a claim for the work of a dentist.',
  gone: false,
};
const run = {
  id: RUN,
  project_id: PROJECT,
  kind: 'map_draft',
  state: 'running',
  done: 10,
  total: 80,
  result: {},
  error: null,
  error_next_step: null,
  created_at: AT,
  finished_at: null,
};
const answers = {
  [`GET ${URL}`]: overview,
  [`GET ${API}/classification/models`]: models,
  [`GET ${URL}/loops`]: [],
  [`GET ${URL}/entries`]: { items: [dental, link], next_cursor: null },
};

function open(more: Record<string, unknown> = {}) {
  const sent = playEngine({ ...answers, ...more });
  show(<CurationScreen params={{}} query={tab} />);
  return sent;
}

const card = async (title: string) => {
  const heading = await screen.findByRole('heading', { name: title });
  return within(heading.closest('section') as HTMLElement);
};

beforeEach(() => {
  globalThis.URL.createObjectURL = () => 'blob:sample';
  globalThis.URL.revokeObjectURL = () => undefined;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

describe('the concept map', () => {
  it('says what is confirmed, what waits, and what a draft would do', async () => {
    const sent = open({ [`POST ${URL}/drafts`]: run, [`GET ${API}/runs/${RUN}`]: run });
    const numbers = await card('Concept map');
    expect(numbers.getByText('1 term, 0 other names, 0 links')).toBeTruthy();
    expect(numbers.getByText('2 terms, 0 other names, 1 link')).toBeTruthy();
    expect(numbers.getByText('1 entry has to be looked at again.')).toBeTruthy();
    expect(numbers.getByText('5 terms are not found in the documents.')).toBeTruthy();

    const draft = await card('Draft with a model');
    expect(draft.getByText(/would read 40 of 40 chunks.*about 80 questions/)).toBeTruthy();
    fireEvent.change(draft.getByLabelText(/Passages to read/), { target: { value: '5' } });
    expect(draft.getByText(/would read 5 of 40 chunks.*about 10 questions/)).toBeTruthy();
    fireEvent.click(draft.getByRole('button', { name: 'Draft the map' }));
    await screen.findByText('10 of 80 steps');
    expect(sent.find((it) => it.call === `POST ${URL}/drafts`)?.body).toEqual({
      project_id: PROJECT,
      settings: { model_id: 'qwen', passages: 5 },
    });
  });

  it('loads the list again when the draft is ready', async () => {
    let state = 'running';
    const sent = open({
      [`GET ${URL}`]: () => ({ ...overview, draft_run: { ...run, state } }),
      [`GET ${API}/runs/${RUN}`]: () => ({ ...run, state }),
    });
    await screen.findByText('10 of 80 steps');
    const lists = () => sent.filter((it) => it.call === `GET ${URL}/entries`).length;
    await waitFor(() => expect(lists()).toBe(1));
    state = 'succeeded';
    sayJobChanged(RUN);
    await waitFor(() => expect(lists()).toBeGreaterThan(1));
  });

  it('confirms chosen entries, and all that the filters show', async () => {
    const sent = open({
      [`POST ${URL}/decisions`]: { changed: 1, in_loop: 0 },
      [`POST ${URL}/decisions/all`]: { changed: 2, in_loop: 1 },
    });
    const table = await screen.findByRole('grid', { name: 'Entries of the map' });
    const row = (await within(table).findByText('dental claim is a kind of claim')).closest(
      '[role="row"]',
    );
    expect(within(row as HTMLElement).getByText('40%')).toBeTruthy();
    expect(within(row as HTMLElement).getByText('3 chunks')).toBeTruthy();
    expect(within(table).getByText('Two meanings')).toBeTruthy();
    fireEvent.click(within(row as HTMLElement).getByRole('checkbox'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${URL}/decisions`)?.body).toEqual({
        project_id: PROJECT,
        entry_ids: [LINK],
        state: 'confirmed',
      }),
    );

    fireEvent.change(await screen.findByLabelText('Show'), { target: { value: 'found' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm all of these' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm all' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${URL}/decisions/all`)?.body).toMatchObject({
        filter: { states: ['draft'], found: 'yes', kinds: [] },
        state: 'confirmed',
      }),
    );
  });

  it('shows the passage of an entry, corrects it and makes two terms one', async () => {
    const sent = open({
      [`GET ${URL}/entries/${TERM}`]: {
        entry: { ...dental, reason: 'passage_changed' },
        passages: [passage, { ...passage, chunk_id: RUN, quote: '', gone: true }],
        names: [],
        links: [link],
      },
      [`GET ${URL}/entries`]: { items: [dental, claim], next_cursor: null },
      [`PUT ${URL}/entries/${TERM}`]: null,
      [`POST ${URL}/terms/${TERM}/merge`]: null,
    });
    fireEvent.click(await screen.findByText('dental claim'));
    const panel = within(await screen.findByRole('dialog'));
    expect(
      await panel.findByText('Nobody uses this entry until you confirm it again.'),
    ).toBeTruthy();
    expect(panel.getByText(/The app is 40% sure.*found it in 1 of 3 passages/)).toBeTruthy();
    expect(panel.getByText(passage.quote)).toBeTruthy();
    expect(panel.getByText('Not in the document any more')).toBeTruthy();
    expect(panel.getByText(/rules for personal data have changed/)).toBeTruthy();
    expect(panel.getByRole('button', { name: 'dental claim is a kind of claim' })).toBeTruthy();

    fireEvent.click(panel.getByRole('button', { name: 'Correct' }));
    fireEvent.change(panel.getByLabelText('Name'), { target: { value: 'tooth claim' } });
    fireEvent.click(panel.getByRole('button', { name: 'Save and confirm' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call.startsWith('PUT'))?.body).toMatchObject({
        text: 'tooth claim',
        definition: dental.definition,
      }),
    );

    fireEvent.click(await panel.findByRole('button', { name: 'It is the same as another term' }));
    fireEvent.click(await panel.findByRole('radio', { name: /claim/ }));
    fireEvent.click(panel.getByRole('button', { name: 'Make them one term' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call.endsWith('/merge'))?.body).toEqual({
        project_id: PROJECT,
        into_id: ID,
      }),
    );
  });

  it('shows links in a circle as errors, and rejects one', async () => {
    const sent = open({
      [`GET ${URL}/loops`]: [[link, back]],
      [`POST ${URL}/decisions`]: { changed: 1, in_loop: 0 },
    });
    const errors = await card('Errors to solve');
    fireEvent.click(
      errors.getByRole('button', { name: 'Reject: claim is a kind of dental claim' }),
    );
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${URL}/decisions`)?.body).toEqual({
        project_id: PROJECT,
        entry_ids: [BACK],
        state: 'rejected',
      }),
    );
  });

  it('shows what is in a file before it imports it', async () => {
    const preview = {
      table: {
        headers: ['Nr', 'Begriff', 'Text'],
        rows: [['1', 'claim', 'A request']],
        columns: { id: 0, term: null },
      },
      terms: 0,
      names: 0,
      links: 0,
      already_there: 0,
      examples: [],
      left_out: [],
      refers_to: [],
    };
    const sent = open({
      [`POST ${URL}/imports/preview`]: (body: unknown) =>
        (body as { columns: { term: number } | null }).columns?.term === 1
          ? {
              ...preview,
              table: { ...preview.table, columns: { id: 0, term: 1 } },
              terms: 1200,
              examples: [{ text: 'claim', identifier: '1', definition: 'A request' }],
              left_out: [{ what: 'Column “Text”', count: 3 }],
              refers_to: ['https://terms.example.com/more.owl'],
            }
          : preview,
      [`POST ${URL}/imports`]: {
        new: 1200,
        changed: 0,
        as_before: 0,
        run: { ...run, kind: 'map_look' },
      },
      [`GET ${API}/runs/${RUN}`]: run,
    });
    const file = await card('Import a map or a glossary');
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(['x'], 'SAMPLE terms.csv')] } });
    expect(await file.findByText('Which column has the terms?')).toBeTruthy();
    fireEvent.change(file.getByLabelText('Term'), { target: { value: '1' } });
    expect(await file.findByText('1,200')).toBeTruthy();
    expect(file.getByText('Column “Text”: 3.')).toBeTruthy();
    expect(file.getByText('https://terms.example.com/more.owl')).toBeTruthy();
    fireEvent.click(file.getByRole('button', { name: 'Import as drafts' }));
    expect(await file.findByText('1,200 new entries, 0 changed, 0 as before.')).toBeTruthy();
    expect(sent.find((it) => it.call === `POST ${URL}/imports`)?.body).toEqual({
      project_id: PROJECT,
      name: 'SAMPLE terms.csv',
      data: btoa('x'),
      columns: { id: 0, term: 1 },
    });
  });

  it('begins with an empty map', async () => {
    const sent = open({
      [`GET ${URL}`]: {
        ...overview,
        settings: { model_id: null, passages: 200 },
        plan: { chunks: 0, passages: 0, documents: 0, questions: 0 },
        counts: [],
        not_found: 0,
        changed: 0,
      },
      [`GET ${URL}/entries`]: { items: [], next_cursor: null },
      [`POST ${URL}/terms`]: { id: ID },
    });
    expect(await screen.findByText('There is no map yet')).toBeTruthy();
    expect(await screen.findByText('There are no entries yet')).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Cut documents' });
    expect(link.getAttribute('href')).toContain('tab=chunks');
    fireEvent.click(screen.getByRole('button', { name: 'Add a term' }));
    const dialog = within(await screen.findByRole('dialog'));
    fireEvent.click(dialog.getByRole('button', { name: 'Add the term' }));
    expect(await dialog.findByText('Type the term.')).toBeTruthy();
    fireEvent.change(dialog.getByLabelText('Term'), { target: { value: 'rider' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Add the term' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${URL}/terms`)?.body).toEqual({
        project_id: PROJECT,
        text: 'rider',
        definition: '',
      }),
    );
  });
});
