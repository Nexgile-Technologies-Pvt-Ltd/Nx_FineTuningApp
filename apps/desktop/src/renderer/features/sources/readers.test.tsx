import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { ScreenProps } from '../../app/feature';
import { ComparisonScreen } from './ComparisonScreen';
import { DocumentsScreen } from './DocumentsScreen';
import { ReadAgainForm } from './DecisionForms';
import { ReadersScreen } from './ReadersScreen';
import { ReadingCard } from './ReadingCard';
import { howWords } from './review';
import { list, play } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';
const HERE = `/connections/${SOURCE}`;

const reader = (kind: string, label: string, more: object = {}) => ({
  kind,
  label,
  summary: `About the ${label}.`,
  reads: ['pdf', 'web', 'lists'],
  works_offline: true,
  gives_places: true,
  gaps: [],
  stops_working: [],
  is_ready: true,
  not_ready: null,
  ...more,
});

const tika = (more: object = {}) =>
  reader('server', 'Tika server of your company', {
    reads: ['pdf', 'web'],
    works_offline: false,
    gives_places: false,
    gaps: ['Slides have no headings.'],
    stops_working: ['The passage on the page is not marked.'],
    ...more,
  });

const server = {
  address: 'https://tika.company.example',
  is_inside: true,
  version: '4.3.0',
  confirmed_by: 'Sample Person',
  confirmed_at: '2026-12-25T09:00:00Z',
  source_count: 2,
};

const readers = (withServer: boolean) => ({
  readers: [
    reader('documents', 'Document reader'),
    reader('built_in', 'Built-in reader', { gaps: ['Scans are not read.'] }),
    withServer ? tika() : tika({ is_ready: false, not_ready: 'No server is set up.' }),
  ],
  groups: [
    { group: 'pdf', label: 'PDF' },
    { group: 'web', label: 'Web pages' },
    { group: 'lists', label: 'CSV and Markdown' },
  ],
  usual: 'documents',
  server: withServer ? server : null,
});

const source = {
  id: SOURCE,
  project_id: PROJECT,
  name: 'Claims',
  reading: { languages: ['de'], readers: {} as Record<string, string> },
  reader_problem: null as object | null,
  documents_by_state: { ready: 3, needs_review: 1, stored: 2 } as Record<string, number>,
};

function showCard(values: object = {}) {
  const onSaved = vi.fn();
  const given = { ...source, ...values } as never;
  render(
    <MemoryRouter>
      <ReadingCard source={given} onSaved={onSaved} />
    </MemoryRouter>,
  );
  return onSaved;
}

function open(Screen: (props: ScreenProps) => React.ReactNode, params = {}) {
  render(
    <MemoryRouter>
      <Screen params={params} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const choose = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  // jsdom has no dialogs yet.
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('says which reader reads what, and what does not work then', async () => {
  play({ 'GET /readers': () => [200, readers(true)] });
  showCard({ reading: { languages: ['en'], readers: { pdf: 'server' } } });
  expect(await screen.findByText('Web pages, CSV and Markdown')).toBeTruthy();
  expect(screen.getByText('https://tika.company.example')).toBeTruthy();
  expect(screen.getByText('The passage on the page is not marked.')).toBeTruthy();
});

it('changes the reader of one type, and keeps the languages', async () => {
  const { calls } = play({
    'GET /readers': () => [200, readers(false)],
    [`PATCH ${HERE}`]: () => [200, source],
  });
  const onSaved = showCard();
  fireEvent.click(await screen.findByRole('button', { name: 'Choose the readers' }));
  expect(screen.getByText(/Documents that were read already stay as they are/)).toBeTruthy();
  const offered = within(screen.getByLabelText('PDF')).getAllByRole('option');
  expect(offered.map((option) => option.textContent)).toEqual([
    'Document reader',
    'Built-in reader',
  ]);
  expect(screen.getByRole('link', { name: 'Set it up' })).toBeTruthy();
  choose('PDF', 'built_in');
  press('Save the readers');
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({
    reading: {
      languages: ['de'],
      readers: { pdf: 'built_in', web: 'documents', lists: 'documents' },
    },
  });
});

it('reads the documents of a source again only after a yes', async () => {
  const { calls } = play({
    'GET /readers': () => [200, readers(false)],
    [`POST ${HERE}/read-again`]: () => [202, { document_count: 4, job_id: 'job-1' }],
  });
  const onSaved = showCard();
  press('Read again');
  const dialog = screen.getByRole('alertdialog', { name: 'Read 4 documents again?' });
  expect(calls.some(({ call }) => call.startsWith('POST'))).toBe(false);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Read again' }));
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
});

it('says why documents wait, and tries again', async () => {
  const problem = {
    title: 'The engine restarts',
    status: 409,
    code: 'core.made_up',
    detail: 'A made-up reason.',
    next_step: 'Wait a moment.',
  };
  let isBack = false;
  play({
    'GET /readers': () => [200, readers(true)],
    [`POST ${HERE}/read`]: () => (isBack ? [202, { job_id: 'job-1' }] : [409, problem]),
  });
  const onSaved = showCard({
    reader_problem: { message: 'The Tika server does not answer.', next_step: 'Check it.' },
  });
  expect(screen.getByText(/2 documents of this source wait to be read/)).toBeTruthy();
  press('Try again');
  expect(await screen.findByText('A made-up reason.')).toBeTruthy();
  isBack = true;
  press('Try again');
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
});

it('sets up the server only with a yes to sending documents', async () => {
  let isThere = false;
  const { calls } = play({
    'GET /readers': () => [200, readers(isThere)],
    'GET /comparisons': () => [200, []],
    'PUT /readers/server': () => {
      isThere = true;
      return [200, server];
    },
    'DELETE /readers/server': () => {
      isThere = false;
      return [204, null];
    },
  });
  open(ReadersScreen);
  expect(await screen.findByText('Scans are not read.')).toBeTruthy();
  expect(screen.getByText('No comparison yet')).toBeTruthy();
  const address = screen.getByLabelText('Address of the Tika server');
  fireEvent.change(address, { target: { value: 'tika' } });
  press('Use this server');
  expect(await screen.findByText(/Enter the address, for example/)).toBeTruthy();
  expect(screen.getByText('Nothing is sent before you say yes to it.')).toBeTruthy();
  expect(calls.some(({ call }) => call.startsWith('PUT'))).toBe(false);
  fireEvent.change(address, { target: { value: 'https://tika.company.example' } });
  fireEvent.click(screen.getByLabelText('Send whole documents to this server'));
  press('Use this server');
  expect(await screen.findByText('Apache Tika 4.3.0')).toBeTruthy();
  expect(calls.find(({ call }) => call.startsWith('PUT'))?.body).toEqual({
    address: 'https://tika.company.example',
    is_inside: true,
    confirmed: true,
  });
  press('Turn off');
  const dialog = screen.getByRole('alertdialog', { name: 'Turn the Tika server off?' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Turn off' }));
  expect(await screen.findByLabelText('Address of the Tika server')).toBeTruthy();
});

const document = (id: string, name: string) => ({
  id,
  project_id: PROJECT,
  name,
  state: 'ready',
  media_type: 'application/pdf',
  size_bytes: 10,
  source_name: 'Claims',
  is_access_known: true,
});

it('compares the documents that somebody marked', async () => {
  const { calls } = play({
    'GET /connections': () => [200, list()],
    'GET /documents': () => [200, list(document('d1', 'a.pdf'), document('d2', 'b.pdf'))],
    'GET /readers': () => [200, readers(true)],
    'POST /comparisons': () => [202, { id: 'c1' }],
  });
  open(DocumentsScreen);
  const boxes = await screen.findAllByRole('checkbox');
  fireEvent.click(boxes.at(-1) as HTMLElement);
  press('Compare readers');
  await screen.findByLabelText('First reader');
  choose('Second reader', 'documents');
  press('Compare');
  expect(await screen.findByText('Choose two different readers.')).toBeTruthy();
  choose('Second reader', 'server');
  expect(screen.getByText('https://tika.company.example')).toBeTruthy();
  press('Compare');
  await waitFor(() =>
    expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toEqual({
      project_id: PROJECT,
      document_ids: ['d2'],
      readers: ['documents', 'server'],
    }),
  );
});

const side = (kind: string, more: object = {}) => ({
  reader: kind,
  parser: kind,
  problem: null,
  has_text: true,
  seconds: 1.25,
  confidence: 1,
  page_count: 2,
  word_count: 120,
  heading_count: 1,
  table_count: 1,
  cell_count: 2,
  field_count: 0,
  has_places: true,
  ...more,
});

const passage = (index: number, kind: string, text: string, table: object | null = null) => ({
  id: `p${index}`,
  index,
  kind,
  text,
  table,
  form_field: null,
  level: null,
  positions: [],
  heading_path: [],
  confidence: null,
});

const cells = (...texts: string[]) => ({
  rows: 1,
  columns: texts.length,
  cells: texts.map((text, column) => ({
    row: 0,
    column,
    text,
    row_span: 1,
    column_span: 1,
    is_header: false,
  })),
});

const text = (...passages: object[]) => ({ passages, page_count: 2, text: '' });

it('shows the tables of both readers side by side', async () => {
  const comparison = {
    id: 'c1',
    project_id: PROJECT,
    readers: ['documents', 'server'],
    state: 'done',
    job_id: null,
    made_by: 'Sample Person',
    made_at: '2026-12-25T09:00:00Z',
    documents: [
      {
        document_id: 'd1',
        name: 'a.pdf',
        version: 1,
        same_words: 0.982,
        sides: [side('documents'), side('server', { confidence: null })],
      },
      {
        document_id: 'd2',
        name: 'b.pdf',
        version: 1,
        same_words: null,
        sides: [
          side('documents', { table_count: 0 }),
          side('server', {
            problem: 'The Tika server does not answer.',
            has_text: false,
            table_count: 0,
          }),
        ],
      },
    ],
  };
  play({
    'GET /comparisons/c1': () => [200, comparison],
    'GET /comparisons/c1/documents/d1': () => [
      200,
      [
        {
          reader: 'documents',
          text: text(
            passage(0, 'heading', 'Amounts'),
            passage(1, 'table', '1 | 1,284', cells('1', '1,284')),
          ),
        },
        { reader: 'server', text: text(passage(0, 'table', '1 1,284', cells('1 1,284'))) },
      ],
    ],
    'GET /comparisons/c1/documents/d2': () => [
      200,
      [
        { reader: 'documents', text: text(passage(0, 'paragraph', 'Made-up text.')) },
        { reader: 'server', text: null },
      ],
    ],
  });
  open(ComparisonScreen, { comparisonId: 'c1' });
  expect(await screen.findByText(/Both readers found 98.2%/)).toBeTruthy();
  const first = await screen.findByRole('region', { name: 'Document reader' });
  const second = screen.getByRole('region', { name: 'Tika server of your company' });
  expect(within(first).getAllByRole('cell')).toHaveLength(2);
  expect(within(second).getAllByRole('cell')).toHaveLength(1);
  expect(within(first).queryByText('Amounts')).toBeNull();
  choose('Show', 'all');
  expect(within(first).getByText('Amounts')).toBeTruthy();
  choose('Document', 'd2');
  expect(await screen.findByText('Made-up text.')).toBeTruthy();
  expect(screen.getAllByText('The Tika server does not answer.').length).toBeGreaterThan(0);
});

it('reads one document again with another reader', async () => {
  play({
    'GET /readers': () => [200, readers(false)],
    'GET /languages': () => [200, [{ code: 'en', name: 'English' }]],
  });
  const onSubmit = vi.fn(async () => undefined);
  const how = { languages: ['en'], force_ocr: false, seconds: 600, reader: 'documents' as const };
  render(<ReadAgainForm how={how} submitLabel="Go" onSubmit={onSubmit} onCancel={vi.fn()} />);
  await screen.findByRole('option', { name: 'Built-in reader' });
  expect(screen.queryByRole('option', { name: /Tika/ })).toBeNull();
  choose('Reader', 'built_in');
  press('Go');
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith({ ...how, reader: 'built_in' }));
  fireEvent.click(screen.getByLabelText('Read every page as a picture'));
  press('Go');
  await waitFor(() =>
    expect(onSubmit).toHaveBeenLastCalledWith({ ...how, force_ocr: true, reader: 'documents' }),
  );
  expect(howWords({ ...how, reader: 'built_in' }, new Map())).toBe(
    'Reader: Built-in reader, language: en, time limit: 10 minutes',
  );
});

it('keeps what somebody chose to see when the second result comes', async () => {
  const later = [side('documents'), side('server')];
  let asked = 0;
  const texts = [
    { reader: 'documents', text: text(passage(0, 'heading', 'Amounts')) },
    { reader: 'server', text: text(passage(0, 'heading', 'Sums')) },
  ];
  play({
    'GET /comparisons/c1': () => {
      asked += 1;
      const sides = later.slice(0, asked);
      const document = { document_id: 'd1', name: 'a.pdf', version: 1, same_words: null, sides };
      return [
        200,
        {
          id: 'c1',
          project_id: PROJECT,
          readers: ['documents', 'server'],
          state: sides.length < 2 ? 'waiting' : 'done',
          job_id: null,
          made_by: 'Sample Person',
          made_at: '2026-12-25T09:00:00Z',
          documents: [document],
        },
      ];
    },
    'GET /comparisons/c1/documents/d1': () => [200, texts.slice(0, asked)],
  });
  open(ComparisonScreen, { comparisonId: 'c1' });
  await screen.findByText('The documents are being read');
  choose('Show', 'all');
  expect(await screen.findByText('Sums', {}, { timeout: 3000 })).toBeTruthy();
  expect(screen.getByText('Amounts')).toBeTruthy();
});
