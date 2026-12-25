import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { sizeChart } from './chunks/sizes';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, show } from './testing';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const URL = `${API}/chunks`;
const DOCUMENT = '01900000-0000-7000-8000-000000000041';
const SET = '01900000-0000-7000-8000-000000000042';
const tab = new URLSearchParams({ project: PROJECT, tab: 'chunks' });
const settings = { method: 'headings', size: 800, overlap: 80, smallest: 80 };
const sizes = {
  chunks: 3,
  tokens: 900,
  smallest: 100,
  median: 300,
  largest: 500,
  above_size: 0,
  bars: [
    { first: 1, last: 80, chunks: 0 },
    { first: 81, last: 160, chunks: 1 },
    { first: 161, last: 560, chunks: 2 },
  ],
};
const overview = {
  settings,
  smallest_size: 50,
  largest_size: 8000,
  current: { id: SET, number: 2, settings, finished_at: AT, sizes },
  older: [{ id: ID, number: 1, settings, finished_at: AT, sizes }],
  documents: 2,
  chunks: 3,
  to_cut: 1,
  out_of_date: [{ reason: 'category_changed', title: 'Category changed', count: 1 }],
  left_out: [{ reason: 'held', title: 'On hold because of personal data', count: 4 }],
  no_headings: 1,
  no_original: 2,
  changes_by_hand: 0,
  changes_to_solve: 0,
  run: null,
};
const chunk = {
  id: ID,
  document_id: DOCUMENT,
  document_name: 'SAMPLE guide.pdf',
  document_version: '3',
  ordinal: 1,
  text: 'Limits\n\nPay at once.',
  repeated_chars: 8,
  token_count: 12,
  kind: 'text',
  heading_path: ['Claims', 'Limits'],
  first_page: 2,
  last_page: 3,
  category_name: 'Claims',
  language: 'en',
  redactions: { person: 2 },
  flags: [{ flag: 'redaction_harms_text', title: 'A sentence says little after the redaction' }],
};
const preview = {
  documents: [
    { id: DOCUMENT, name: 'SAMPLE guide.pdf', sizes: [100, 300, 500], fell_back_to_window: true },
  ],
  usable: 40,
  sizes,
  shown_document_id: DOCUMENT,
  chunks: [chunk],
};
const run = {
  id: ID,
  project_id: PROJECT,
  kind: 'chunks',
  state: 'succeeded',
  done: 3,
  total: 3,
  result: {},
  error: null,
  error_next_step: null,
  created_at: AT,
  finished_at: AT,
};
const NEXT = '01900000-0000-7000-8000-000000000043';
const EDIT = '01900000-0000-7000-8000-000000000044';
const next = { ...chunk, id: NEXT, ordinal: 2, text: 'Ask first.', repeated_chars: 0, flags: [] };
const details = {
  chunk,
  own_text: 'Pay at once. Ask the lead.',
  before: 'The text before.',
  after: 'The text after.',
  document_path: 'Claims/SAMPLE guide.pdf',
  source_name: 'Sample folder',
  held: false,
  out_of_date: [],
  may_change: true,
  split_places: [{ at: 13, begins: 'Ask the lead.' }],
  next_chunk: next,
  by_hand: null,
  now_instead: [],
  pairs: [],
  more_pairs: false,
};
const pair = {
  dataset_version_id: SET,
  dataset_name: 'SAMPLE claims',
  version_number: 2,
  row_id: ID,
  chunk_id: ID,
  question: 'When do we pay?',
  answer: 'At once.',
};
const engine = {
  [`GET ${URL}`]: overview,
  [`GET ${URL}/pairs`]: { pairs: [], more: false },
  [`GET ${URL}/datasets`]: [
    {
      dataset_version_id: 'v1',
      name: 'SAMPLE claims v1',
      chunks: 5,
      out_of_date: [
        { reason: 'redaction_rules_changed', title: 'Rules for personal data changed', count: 5 },
      ],
    },
  ],
  [`GET ${URL}/items`]: { items: [chunk], next_cursor: null },
  [`GET ${URL}/items/${ID}`]: details,
  [`POST ${URL}/preview`]: preview,
  [`POST ${URL}/runs`]: run,
  [`POST ${URL}/runs/repeat`]: run,
};

function bodyOf(sent: { call: string; body: unknown }[], call: string) {
  return sent.find((row) => row.call === call)?.body;
}

describe('chunks', () => {
  it('sends a user without sorted documents to the categories', async () => {
    playEngine({
      ...engine,
      [`GET ${URL}`]: { ...overview, current: null, older: [], documents: 0, to_cut: 0 },
      [`GET ${URL}/datasets`]: [],
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('No document can be cut yet');
    screen.getByRole('link', { name: 'Sort the documents' });
    expect(screen.queryByRole('button', { name: 'Cut all documents' })).toBeNull();
  });

  it('says what is not in use, and which datasets are out of date', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('1 document is new or changed, and not in use yet.');
    screen.getByText(/Category changed: 1/);
    screen.getByText(/On hold because of personal data: 4/);
    screen.getByText(/1 document has no headings, so the app cut by size there/);
    screen.getByText('Rules for personal data changed: 5 chunks');
    screen.getByText('Out of date');
    fireEvent.click(screen.getByRole('button', { name: 'Bring up to date' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/runs/repeat`)).toEqual({ project_id: PROJECT }),
    );
  });

  it('refuses an overlap above half of the size before anything is sent', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.change(await screen.findByLabelText('Overlap'), { target: { value: '800' } });
    screen.getByText(/Choose at most 400/);
    fireEvent.click(screen.getByRole('button', { name: 'Show a preview' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cut all documents' }));
    expect(sent.every((row) => row.call.startsWith('GET'))).toBe(true);
  });

  it('shows a preview with sizes and passages, and then cuts with the same settings', async () => {
    const sent = playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(await screen.findByLabelText('By size'));
    fireEvent.change(screen.getByLabelText('Largest size'), { target: { value: '500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Show a preview' }));
    const area = await screen.findByRole('region', { name: 'Preview' });
    within(area).getByText('Preview: By size, up to 500 tokens, overlap 80');
    within(area).getByText('This document has no headings, so it is cut by size.');
    within(area).getByText('Repeated:');
    within(area).getByText(/12 tokens, pages 2 to 3, Claims › Limits/);
    within(area).getByText('2 more chunks of this document are not shown.');
    fireEvent.click(screen.getByRole('button', { name: 'Cut all documents' }));
    const chosen = { method: 'window', size: 500, overlap: 80, smallest: null };
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/runs`)).toEqual({ project_id: PROJECT, settings: chosen }),
    );
    fireEvent.change(screen.getByLabelText('Largest size'), { target: { value: '600' } });
    within(area).getByText('You changed the settings since this preview.');
  });

  it('opens a chunk at its place in the document', async () => {
    playEngine(engine);
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(await screen.findByText('Claims › Limits'));
    const panel = await screen.findByRole('dialog', { name: 'Chunk 2 of SAMPLE guide.pdf' });
    await within(panel).findByText(/The text before/);
    within(panel).getByText('Sample folder, Claims/SAMPLE guide.pdf');
    within(panel).getByText('pages 2 to 3, version 3');
    within(panel).getByText('person: 2');
  });
});

async function openChunk() {
  fireEvent.click(await screen.findByText('Claims › Limits'));
  const panel = await screen.findByRole('dialog', { name: 'Chunk 2 of SAMPLE guide.pdf' });
  await within(panel).findByText(/The text before/);
  return panel;
}

describe('changing a chunk by hand', () => {
  const made = {
    ...chunk,
    id: NEXT,
    text: 'Limits\n\nPay within 9 days.',
    flags: [
      { flag: 'contains_added_text', title: 'Contains text that does not stand in the document' },
      { flag: 'edited_by_hand', title: 'Changed by hand' },
    ],
  };
  const changed = {
    ...details,
    chunk: made,
    own_text: 'Pay within 9 days.',
    by_hand: {
      edit_id: EDIT,
      kind: 'change',
      made_by: 'Sample Owner',
      made_at: AT,
      originals: [chunk],
      segments: [
        { side: 'both', text: 'Pay ', matters: false },
        { side: 'one', text: 'at once', matters: false },
        { side: 'two', text: 'within 9 days', matters: true },
      ],
    },
  };

  it('changes the text and shows it next to the document', async () => {
    const sent = playEngine({
      ...engine,
      [`POST ${URL}/edits/change`]: [made],
      [`GET ${URL}/items/${NEXT}`]: changed,
    });
    show(<CurationScreen params={{}} query={tab} />);
    const panel = await openChunk();
    fireEvent.click(within(panel).getByRole('button', { name: 'Change the text' }));
    const field = within(panel).getByLabelText('Text of the chunk');
    expect(field).toHaveProperty('value', 'Pay at once. Ask the lead.');
    fireEvent.click(within(panel).getByRole('button', { name: 'Save the text' }));
    within(panel).getByText('The text is the same as before.');
    fireEvent.change(field, { target: { value: 'Pay within 9 days.' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Save the text' }));
    await within(panel).findByText('Some words do not stand in the document.');
    expect(bodyOf(sent, `POST ${URL}/edits/change`)).toEqual({
      project_id: PROJECT,
      chunk_id: ID,
      text: 'Pay within 9 days.',
    });
    expect(within(panel).getByText('at once').tagName).toBe('DEL');
    expect(within(panel).getByText('within 9 days').tagName).toBe('INS');
    within(panel).getByText('What the document says here');
  });

  it('splits at a sentence and joins with the next chunk', async () => {
    const sent = playEngine({
      ...engine,
      [`POST ${URL}/edits/split`]: [chunk, next],
      [`POST ${URL}/edits/join`]: [chunk],
    });
    show(<CurationScreen params={{}} query={tab} />);
    const panel = await openChunk();
    fireEvent.click(within(panel).getByRole('button', { name: 'Split' }));
    fireEvent.click(within(panel).getByRole('button', { name: 'Split' }));
    within(panel).getByText('Choose where to split.');
    fireEvent.click(within(panel).getByLabelText('Ask the lead.'));
    fireEvent.click(within(panel).getByRole('button', { name: 'Split' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/edits/split`)).toEqual({
        project_id: PROJECT,
        chunk_id: ID,
        at: 13,
      }),
    );
    fireEvent.click(within(panel).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(within(panel).getByRole('button', { name: 'Join with the next one' }));
    within(panel).getByText('Ask first.');
    fireEvent.click(within(panel).getByRole('button', { name: 'Join' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/edits/join`)).toEqual({
        project_id: PROJECT,
        chunk_ids: [ID, NEXT],
      }),
    );
  });

  it('drops a chunk and says how to take that back', async () => {
    const sent = playEngine({ ...engine, [`POST ${URL}/edits/drop`]: null });
    show(<CurationScreen params={{}} query={tab} />);
    const panel = await openChunk();
    fireEvent.click(within(panel).getByRole('button', { name: 'Do not use it' }));
    await screen.findByText(/take that back under “Changes by hand”/);
    expect(bodyOf(sent, `POST ${URL}/edits/drop`)).toEqual({
      project_id: PROJECT,
      chunk_ids: [ID],
    });
    expect(screen.queryByRole('dialog', { name: /Chunk 2/ })).toBeNull();
  });

  it('says why a chunk cannot be split or joined, and lets nobody change an old one', async () => {
    playEngine({
      ...engine,
      [`GET ${URL}/items/${ID}`]: { ...details, split_places: [], next_chunk: null },
    });
    show(<CurationScreen params={{}} query={tab} />);
    let panel = await openChunk();
    within(panel).getByText('It has only one sentence.');
    within(panel).getByText('It is the last chunk of the document.');
    cleanup();
    playEngine({
      ...engine,
      [`GET ${URL}/items/${ID}`]: {
        ...details,
        may_change: false,
        now_instead: [next],
        out_of_date: [{ reason: 'edited_by_hand', title: 'Changed by hand', count: 1 }],
        pairs: [pair],
      },
      [`GET ${URL}/items/${NEXT}`]: { ...details, chunk: next, own_text: next.text },
    });
    show(<CurationScreen params={{}} query={tab} />);
    panel = await openChunk();
    expect(within(panel).queryByRole('button', { name: 'Split' })).toBeNull();
    expect(within(panel).getByRole('link', { name: 'When do we pay?' }).getAttribute('href')).toBe(
      `/datasets/versions/${SET}?row=${ID}`,
    );
    fireEvent.click(within(panel).getByRole('button', { name: 'Open what is used now' }));
    await screen.findByRole('dialog', { name: 'Chunk 3 of SAMPLE guide.pdf' });
  });

  const edit = {
    id: EDIT,
    kind: 'drop',
    state: 'applied',
    document_id: DOCUMENT,
    document_name: 'SAMPLE guide.pdf',
    before: ['Pay at once.'],
    after: [],
    segments: [],
    made_by: 'Sample Owner',
    made_at: AT,
    now: null,
    against_now: [],
    fits_here: false,
  };

  it('takes a change back, and says when a later change is in the way', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${URL}`]: { ...overview, changes_by_hand: 1 },
      [`GET ${URL}/edits`]: { items: [edit], next_cursor: null },
      [`POST ${URL}/edits/${EDIT}/undo`]: null,
    });
    show(<CurationScreen params={{}} query={tab} />);
    fireEvent.click(
      await screen.findByRole('button', { name: 'Undo: Not used, SAMPLE guide.pdf' }),
    );
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/edits/${EDIT}/undo`)).toEqual({ project_id: PROJECT }),
    );
    await screen.findByText('No pair has to be looked at');
  });

  it('shows a conflict against the text of today, and uses a corrected text there', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${URL}`]: { ...overview, changes_to_solve: 1 },
      [`GET ${URL}/edits`]: {
        items: [
          {
            ...edit,
            kind: 'change',
            state: 'conflict',
            after: ['Pay in a week.'],
            now: next,
            against_now: [
              { side: 'one', text: 'Ask first.', matters: false },
              { side: 'two', text: 'Pay in a week.', matters: false },
            ],
            fits_here: true,
          },
        ],
        next_cursor: null,
      },
      [`POST ${URL}/edits/${EDIT}/use-here`]: [next],
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('1 change by hand does not fit the text of today.');
    const list = await screen.findByRole('list', { name: 'Changes to decide' });
    within(list).getByText('Only in the document of today');
    within(list).getByRole('button', { name: 'Give up the change' });
    fireEvent.click(within(list).getByRole('button', { name: 'Use the changed text here' }));
    fireEvent.change(within(list).getByLabelText('Text of the chunk'), {
      target: { value: 'Ask first, pay in a week.' },
    });
    fireEvent.click(within(list).getByRole('button', { name: 'Use this text' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/edits/${EDIT}/use-here`)).toEqual({
        project_id: PROJECT,
        chunk_id: NEXT,
        text: 'Ask first, pay in a week.',
      }),
    );
  });

  it('lists the pairs that cite a changed chunk until a person says they are right', async () => {
    const sent = playEngine({
      ...engine,
      [`GET ${URL}/pairs`]: { pairs: [pair], more: false },
      [`POST ${URL}/pairs/still-right`]: null,
    });
    show(<CurationScreen params={{}} query={tab} />);
    await screen.findByText('Training pairs to look at again');
    fireEvent.click(await screen.findByRole('button', { name: 'Still right: When do we pay?' }));
    await waitFor(() =>
      expect(bodyOf(sent, `POST ${URL}/pairs/still-right`)).toEqual({
        project_id: PROJECT,
        row_id: ID,
        chunk_id: ID,
      }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'See what changed: When do we pay?' }));
    const panel = await screen.findByRole('dialog', { name: 'When do we pay?' });
    await within(panel).findByText(/The text before/);
    expect(within(panel).queryByRole('button', { name: 'Split' })).toBeNull();
  });
});

describe('the chart of sizes', () => {
  const data = { sizes, size: 800, name: 'Preview' };

  it('says when most chunks are far below the chosen size', () => {
    expect(sizeChart.headline(data)).toMatchObject({ action: null, tone: 'info' });
    const small = { ...sizes, bars: [{ first: 1, last: 160, chunks: 3 }] };
    expect(sizeChart.headline({ ...data, sizes: small })).toMatchObject({
      finding: '3 of 3 chunks are smaller than a fifth of the size you chose (100%)',
      tone: 'warn',
    });
  });
});
