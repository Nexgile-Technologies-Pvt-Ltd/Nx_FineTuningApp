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
const engine = {
  [`GET ${URL}`]: overview,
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
  [`GET ${URL}/items/${ID}`]: {
    chunk,
    before: 'The text before.',
    after: 'The text after.',
    document_path: 'Claims/SAMPLE guide.pdf',
    source_name: 'Sample folder',
    held: false,
    out_of_date: [],
  },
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
