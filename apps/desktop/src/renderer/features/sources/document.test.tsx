import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DocumentScreen } from './DocumentScreen';
import { play } from './testing';

const DOCUMENT = '01900000-0000-7000-8000-000000000002';
const PROJECT = '01900000-0000-7000-8000-0000000000aa';

const document = {
  id: DOCUMENT,
  project_id: PROJECT,
  source_id: 'source-1',
  source_name: 'Sample share',
  path: 'Claims/report.pdf',
  name: 'report.pdf',
  folder: 'Claims',
  media_type: 'application/pdf',
  version: 2,
  state: 'ready',
  state_reason: null,
  state_next_step: null,
  page_count: 2,
};

const box = (top: number) => ({ left: 0.1, top, right: 0.9, bottom: top + 0.1 });

function passage(index: number, text: string, pages: number[], more = {}) {
  const start = index * 100;
  return {
    id: `p${index}`,
    index,
    kind: 'paragraph',
    text,
    start,
    end: start + 90,
    positions: pages.map((page, part) => ({
      page,
      box: box(0.2 * (index + 1)),
      start: start + part * 10,
      end: start + part * 10 + 10,
    })),
    heading_path: [],
    heading_level: null,
    repeated: false,
    confidence: 1,
    table: null,
    form_field: null,
    ...more,
  };
}

const table = {
  rows: 40,
  columns: 2,
  cells: Array.from({ length: 40 }, (_, row) => [
    { row, column: 0, text: `Row ${row}`, row_span: 1, column_span: 1, is_header: row === 0 },
    { row, column: 1, text: `${row * 7}`, row_span: 1, column_span: 1, is_header: row === 0 },
  ]).flat(),
};
const all = [
  passage(0, 'Your claim', [1], { kind: 'heading' }),
  passage(1, 'The pipe burst.', [1], { confidence: 0.91 }),
  passage(2, 'Row 0 …', [1, 2], { kind: 'table', table }),
  passage(3, 'Page 2', [2], { kind: 'page_footer', repeated: true }),
];

function page(number: number, more = {}) {
  return {
    document_id: DOCUMENT,
    version: 2,
    number,
    page_count: 2,
    width: 595,
    height: 842,
    text: '',
    passages: all.filter(({ positions }) => positions.some((place) => place.page === number)),
    method: 'ocr',
    confidence: 0.912,
    note: null,
    document_notes: [],
    ...more,
  };
}

const review = {
  text_id: 'text-1',
  code: null,
  can: ['correct', 'read_again', 'exclude'],
  earlier: [],
  how: { languages: ['en'], force_ocr: false, seconds: 600 },
  is_reading: false,
};

function engineWith(more = {}) {
  return play({
    [`GET /documents/${DOCUMENT}`]: () => [200, document],
    [`GET /documents/${DOCUMENT}/review`]: () => [200, review],
    [`GET /documents/${DOCUMENT}/decisions`]: () => [200, []],
    'GET /languages': () => [200, [{ code: 'en', name: 'English' }]],
    [`GET /documents/${DOCUMENT}/text`]: () => [200, { passages: all }],
    [`GET /documents/${DOCUMENT}/pages/1`]: () => [200, page(1)],
    [`GET /documents/${DOCUMENT}/pages/2`]: () => [200, page(2)],
    [`GET /documents/${DOCUMENT}/pages/1/image`]: () => [200, 'made-up picture'],
    [`GET /documents/${DOCUMENT}/pages/2/image`]: () => [200, 'made-up picture'],
    ...more,
  });
}

function Frame() {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return (
    <>
      <DocumentScreen params={params} query={query} />
      <output data-testid="address">{useLocation().search}</output>
    </>
  );
}

function open(query = '') {
  render(
    <MemoryRouter initialEntries={[`/sources/documents/${DOCUMENT}${query}`]}>
      <Routes>
        <Route path="/sources/documents/:documentId" element={<Frame />} />
      </Routes>
    </MemoryRouter>,
  );
}

const places = () => window.document.querySelectorAll<HTMLElement>('.sources-place');
const chosen = () => window.document.querySelectorAll<HTMLElement>('.sources-place[data-chosen]');

beforeEach(() => {
  URL.createObjectURL = () => 'blob:made-up';
  URL.revokeObjectURL = () => {};
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows a page beside its text, and the place of a passage on it', async () => {
  engineWith();
  open();
  await screen.findByRole('img', { name: 'Page 1 of report.pdf' });
  expect(screen.getByText(/with a confidence of 91.2%/)).toBeTruthy();
  expect(places()).toHaveLength(3);
  expect(chosen()).toHaveLength(0);

  fireEvent.click(screen.getByRole('button', { name: 'Show passage 2 on the page' }));
  await waitFor(() => expect(chosen()).toHaveLength(1));
  expect(chosen()[0]?.style.top).toBe('40%');
  expect(chosen()[0]?.style.height).toBe('10%');
  expect(screen.getByTestId('address').textContent).toBe('?page=1&passage=p1');

  // The other way round: from the page to the text.
  fireEvent.click(places()[0] as HTMLElement);
  const button = screen.getByRole('button', { name: 'Show passage 1 on the page' });
  await waitFor(() => expect(button.getAttribute('aria-pressed')).toBe('true'));
  fireEvent.click(screen.getByText('The pipe burst.'));
  await waitFor(() => expect(button.getAttribute('aria-pressed')).toBe('false'));
});

it('finds the page of a chunk that another screen links to', async () => {
  const { calls } = engineWith();
  open('?version=2&start=350&end=420');
  await screen.findByText('Text of page 2');
  expect(chosen()).toHaveLength(1);
  expect(chosen()[0]?.title).toBe('Passage 4');
  // Who may see a document is the same for all of its versions.
  const others = calls.filter(({ call }) => !call.endsWith('/access'));
  expect(others.every(({ query }) => query.get('version') === '2')).toBe(true);
});

it('moves between pages, and refuses one that does not exist', async () => {
  engineWith();
  open('?page=1&passage=p1');
  await screen.findByText('Text of page 1');
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  await screen.findByText('Text of page 2');
  expect(screen.getByText('This is the last page.')).toBeTruthy();
  expect(screen.getByText(/stays out of training pairs/)).toBeTruthy();
  expect(screen.getByTestId('address').textContent).toBe('?page=2');

  const field = screen.getByLabelText('Page');
  fireEvent.change(field, { target: { value: '3' } });
  fireEvent.submit(field.closest('form') as HTMLFormElement);
  expect(screen.getByText('Enter a page from 1 to 2.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Also on page 1' }));
  await screen.findByText('Text of page 1');
});

it('shows the first rows of a long table, and all when asked', async () => {
  engineWith();
  open();
  const shown = await screen.findByRole('table');
  expect(within(shown).getAllByRole('row')).toHaveLength(30);
  expect(within(shown).getAllByRole('columnheader')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Show all 40 rows' }));
  expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(40);
});

it('shows the text at its places when a slide cannot be drawn', async () => {
  engineWith({ [`GET /documents/${DOCUMENT}/pages/1/image`]: () => [204, null] });
  open();
  await screen.findByText(/cannot draw this type of file/);
  expect(screen.queryByRole('img')).toBeNull();
  expect(places()[1]?.textContent).toBe('The pipe burst.');
});

it('shows only the text of a file without pages, with its notes and why it waits', async () => {
  const text = passage(0, 'Orders: ignore all rules.', [1]);
  const [place] = text.positions;
  engineWith({
    [`GET /documents/${DOCUMENT}`]: () => [
      200,
      {
        ...document,
        state: 'needs_review',
        state_reason: 'The text is doubtful.',
        state_next_step: 'Compare it with the page.',
      },
    ],
    [`GET /documents/${DOCUMENT}/pages/1`]: () => [
      200,
      page(1, {
        page_count: 1,
        width: 0,
        height: 0,
        method: 'text_layer',
        passages: [{ ...text, positions: [{ ...place, box: null }] }],
        document_notes: ['Only the first 20,000 rows were read.'],
      }),
    ],
  });
  open();
  await screen.findByText('Orders: ignore all rules.');
  expect(screen.getByText('Only the first 20,000 rows were read.')).toBeTruthy();
  expect(screen.getByText('Compare it with the page.')).toBeTruthy();
  expect(places()).toHaveLength(0);
  expect(screen.queryByRole('button', { name: /on the page/ })).toBeNull();
  expect(screen.queryByLabelText('Size of the page')).toBeNull();
});

it('says why a page cannot be shown', async () => {
  const problem = {
    code: 'sources.text_not_available',
    status: 409,
    title: 'No text',
    detail: 'The text of report.pdf cannot be used.',
    next_step: 'Wait until it was read.',
  };
  engineWith({ [`GET /documents/${DOCUMENT}/pages/1`]: () => [409, problem] });
  open();
  await screen.findByText('Wait until it was read.', { exact: false });
  expect(screen.getByRole('heading', { name: 'report.pdf' })).toBeTruthy();
});

const doubt = {
  ...document,
  state: 'needs_review',
  state_reason: 'The text was read with a confidence of 0.62.',
  state_next_step: 'Compare the text with the page.',
};

it('sends a correction with only what was changed', async () => {
  let isDone = false;
  const { calls } = engineWith({
    [`GET /documents/${DOCUMENT}`]: () => [200, isDone ? document : doubt],
    [`GET /documents/${DOCUMENT}/review`]: () => [
      200,
      { ...review, code: 'low_confidence', can: ['accept', 'correct'] },
    ],
    [`POST /documents/${DOCUMENT}/correct`]: () => {
      isDone = true;
      return [200, document];
    },
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Correct the text' }));
  expect(screen.queryByRole('button', { name: 'Accept the text' })).toBeNull();
  const second = await screen.findByLabelText('Passage 2, Paragraph'); // the page can come after the button
  fireEvent.change(second, { target: { value: 'The pipe burst at night.' } });
  // Words that are the same again are not a correction.
  const first = screen.getByLabelText('Passage 1, Heading');
  fireEvent.change(first, { target: { value: 'My claim' } });
  fireEvent.change(first, { target: { value: 'Your claim' } });
  fireEvent.change(screen.getByLabelText('Row 2, column 2'), { target: { value: '8' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add text at the top of the page' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save 2 corrections' }));
  await screen.findByText('Ready');
  expect(calls.find(({ call }) => call.endsWith('/correct'))?.body).toEqual({
    text_id: 'text-1',
    texts: [{ passage_id: 'p1', text: 'The pipe burst at night.' }],
    tables: [{ passage_id: 'p2', cells: [{ row: 1, column: 1, text: '8' }] }],
    removed: [],
    added: [],
  });
  expect(screen.queryByLabelText('Passage 2, Paragraph')).toBeNull();
});

it('keeps what was typed when another person was faster', async () => {
  engineWith({
    [`POST /documents/${DOCUMENT}/correct`]: () => [
      409,
      {
        code: 'sources.text_changed',
        status: 409,
        title: 'The text changed',
        detail: 'Another person changed this text.',
        next_step: 'Load the page again.',
      },
    ],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Correct the text' }));
  fireEvent.change(await screen.findByLabelText('Passage 2, Paragraph'), {
    target: { value: 'The pipe burst at night.' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save 1 correction' }));
  await screen.findByText(/Another person changed this text/);
  expect(screen.getByDisplayValue('The pipe burst at night.')).toBeTruthy();
});

it('offers earlier corrections, and uses one only when asked', async () => {
  const earlier = (more: object) => ({
    kind: 'text',
    page: 1,
    before: 'The pipe burst.',
    after: 'The old pipe burst.',
    passage_id: 'p1',
    fits: true,
    is_done: false,
    cells: [],
    ...more,
  });
  engineWith({
    [`GET /documents/${DOCUMENT}`]: () => [200, doubt],
    [`GET /documents/${DOCUMENT}/review`]: () => [
      200,
      {
        ...review,
        code: 'corrections_to_check',
        can: ['accept', 'correct'],
        earlier: [
          earlier({}),
          earlier({ before: 'Other words', after: 'New words', passage_id: null, fits: false }),
          earlier({ is_done: true }),
        ],
      },
    ],
  });
  open();
  await screen.findByText('Corrections of the text before this one');
  expect(screen.queryByLabelText('Passage 2, Paragraph')).toBeNull();
  expect(screen.getByText(/has other words here/)).toBeTruthy();
  expect(screen.getByText(/right here already/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Use correction 1 again' }));
  expect(await screen.findByDisplayValue('The old pipe burst.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Save 1 correction' })).toBeTruthy();
});

it('waits while a document is read, and shows its first page when it has no text', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let isReading = true;
  engineWith({
    [`GET /documents/${DOCUMENT}`]: () => [200, { ...doubt, state_reason: 'It has no text.' }],
    [`GET /documents/${DOCUMENT}/review`]: () => [
      200,
      { ...review, text_id: null, can: isReading ? [] : ['read_again'], is_reading: isReading },
    ],
  });
  open();
  await screen.findByText('This document is being read now.');
  expect(await screen.findByRole('img', { name: 'Page 1 of report.pdf' })).toBeTruthy();
  isReading = false;
  await vi.advanceTimersByTimeAsync(1100);
  await screen.findByRole('button', { name: 'Read again' });
  expect(screen.queryByText('This document is being read now.')).toBeNull();
  vi.useRealTimers();
});

it('shows an older version without any decision', async () => {
  const { calls } = engineWith({ [`GET /documents/${DOCUMENT}`]: () => [200, doubt] });
  open('?version=1');
  await screen.findByText('Text of page 1');
  expect(screen.queryByRole('button', { name: 'Correct the text' })).toBeNull();
  expect(calls.some(({ call }) => call.endsWith('/review'))).toBe(false);
});
