import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { ImportUsageScreen } from './ImportUsageScreen';
import { headline, type Item, type Preview, type Ranking, type UsageFile } from './text';
import { UsageScreen } from './UsageScreen';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const FILE = '0193f000-0000-7000-8000-000000000002';
const IMPORT = '0193f000-0000-7000-8000-000000000003';

const money = (micros: number, currency = 'USD') => ({ amount_micros: String(micros), currency });

/** Made-up use of tokens. */
function item(
  name: string | null,
  spend: number | null,
  share: number | null,
  ratio = '4.0',
): Item {
  return {
    name,
    lines: 2,
    requests: '20',
    lines_without_requests: 0,
    input_tokens: '4000',
    output_tokens: '1000',
    assumed_output_tokens: '0',
    lines_without_input: 0,
    lines_without_output: 0,
    ratio,
    spend:
      spend === null
        ? []
        : [
            {
              amount: money(spend),
              from_file: money(spend),
              calculated: money(0),
              estimated: money(0),
            },
          ],
    lines_without_spend: spend === null ? 2 : 0,
    share_percent: share,
    first_day: '2026-11-01',
    last_day: '2026-11-30',
  };
}

const ranking: Ranking = {
  group_by: 'task',
  sort: 'spend',
  currency: 'USD',
  currencies: ['USD'],
  items: [
    item('Sample claims', 95_000_000, 95, '2.0'),
    item('Sample letters', 5_000_000, 5, '9.0'),
    item(null, null, null),
  ],
  total: { ...item(null, 100_000_000, 100), lines_without_spend: 2 },
  gaps: [
    {
      model: 'sample-model',
      basis: 'unknown',
      why: 'no_price',
      text: 'The price book has no price for this model name.',
      lines: 2,
      requests: '20',
    },
  ],
};
const file: UsageFile = {
  id: FILE,
  name: 'sample.csv',
  size: '100',
  columns: [
    { name: 'when', examples: ['03/04/2026'], is_text: false },
    { name: 'tokens', examples: ['1.000'], is_text: false },
    { name: 'prompt', examples: [], is_text: true },
  ],
  mapping: {
    columns: { day: 'when', input_tokens: 'tokens' },
    cached_is_extra: false,
    time_zone: 'UTC',
  } as UsageFile['mapping'],
  mapping_name: null,
};
const preview: Preview = {
  mapping: file.mapping,
  questions: [
    {
      code: 'date_order',
      text: 'Is the first number of a date the day or the month?',
      needed: true,
      examples: ['03/04/2026'],
    },
  ],
  lines: [
    {
      line: 2,
      cells: { day: '03/04/2026', input_tokens: '1.000' } as Preview['lines'][number]['cells'],
      problem: 'The date can be read in two ways',
      day: null,
      time: null,
      zone_assumed: false,
      task: null,
      agent: null,
      model: null,
      requests: null,
      input_tokens: null,
      output_tokens: null,
      output_assumed: false,
      spend: null,
    },
  ],
  sample_lines: 1,
  skipped: [],
  assumptions: [],
  already_imported: null,
};
const running = {
  id: IMPORT,
  project_id: PROJECT,
  file_name: 'sample.csv',
  size: '100',
  state: 'done',
  started_at: '2026-12-25T09:00:00Z',
  finished_at: '2026-12-25T09:00:01Z',
  percent: 100,
  lines_read: 3,
  mapping: file.mapping,
  report: {
    lines: 3,
    counted: 2,
    requests: '20',
    input_tokens: '4000',
    output_tokens: '0',
    assumed_output_tokens: '1000',
    spend: { USD: '1.5' },
    without: { task: 2 },
    skipped: [
      {
        code: 'no_date',
        text: 'The line has no date',
        count: 1,
        lines: [4],
        examples: [],
      },
    ],
    assumptions: ['Each line counts as one request.'],
    shared_days: [{ file_name: 'other.csv', days: 2 }],
  },
  problem: null,
  next_step: null,
  other_import: null,
};

function playEngine(answers: Record<string, unknown>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const name = `${method} ${path.split('?')[0]?.replace('/api/v1/fit/usage', '')}`;
    const found = answers[name];
    const body = typeof found === 'function' ? found() : found;
    const status = body === undefined ? 404 : 200;
    return { status, contentType: 'application/json', body: JSON.stringify(body ?? {}) };
  });
  // The desktop app hands over a place on the disk, and never the content of the file.
  const files = {
    fromDrop: async () => [{ id: 'handle-1', kind: 'file' as const, name: 'sample.csv' }],
    release: async () => undefined,
  };
  window.nx = { request, api: {}, files } as unknown as Bridge;
  return request;
}

const props = { params: {}, query: new URLSearchParams(), projectId: PROJECT };

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(cleanup);

it('says first that one task has nearly all the spend', async () => {
  playEngine({ 'GET /ranking': ranking });
  render(<UsageScreen {...props} />, { wrapper: MemoryRouter });
  await screen.findByText('“Sample claims” alone is 95% of the known spend.');
  expect(screen.getByText(/The spend of 2 lines is not known/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Choose a price for “sample-model”' })).toBeTruthy();
});

it('sorts by spend, volume and ratio, with unknown values last', async () => {
  playEngine({ 'GET /ranking': ranking });
  render(<UsageScreen {...props} />, { wrapper: MemoryRouter });
  const table = await screen
    .findByRole('grid', { name: 'Token use by task' })
    .catch(() => screen.findByRole('table', { name: 'Token use by task' }));
  const names = () =>
    within(table)
      .getAllByText(/^Sample (claims|letters)$|^No task name$/)
      .map((cell) => cell.textContent);
  expect(names()).toEqual(['Sample claims', 'Sample letters', 'No task name']);
  fireEvent.click(within(table).getByRole('button', { name: /Input for each output token/ }));
  fireEvent.click(within(table).getByRole('button', { name: /Input for each output token/ }));
  expect(names()[0]).toBe('Sample letters');
});

it('words the headline by what is known', () => {
  const two = { ...ranking, items: ranking.items.slice(0, 2) };
  const total = { ...ranking.total, lines_without_spend: 0 };
  expect(headline({ ...two, total })).toBe('“Sample claims” alone is 95% of the spend.');
  expect(headline({ ...two, total, currencies: ['USD', 'EUR'] })).toBe(
    '“Sample claims” alone is 95% of the spend in USD.',
  );
  const even = [item('a', 40, 40), item('b', 35, 35)];
  expect(headline({ ...two, total, items: even })).toBe('“a” costs the most: 40% of the spend.');
  expect(headline({ ...two, items: [item(null, null, null)] })).toBeNull();
});

it('waits for the answers that a file needs, and never offers a column with prompts', async () => {
  let answered = false;
  const request = playEngine({
    'POST /files': file,
    [`POST /files/${FILE}/preview`]: () => (answered ? { ...preview, questions: [] } : preview),
    'POST /imports': running,
    [`GET /imports/${IMPORT}`]: running,
  });
  render(<ImportUsageScreen {...props} />, { wrapper: MemoryRouter });
  const chosen = new File(['when,tokens\n'], 'sample.csv', { type: 'text/csv' });
  fireEvent.change(screen.getByTestId('file-input-A CSV or JSONL file with token use'), {
    target: { files: [chosen] },
  });
  await screen.findByText(/the day or the month\? For example “03\/04\/2026”/);
  expect(request.mock.calls[0]?.[0].body).toBe('{"path":{"$handle":"handle-1"}}');
  expect(screen.getByText(/Not read, because it holds texts such as prompts: prompt/)).toBeTruthy();
  const task = screen.getByLabelText<HTMLSelectElement>('Task');
  expect([...task.options].map((it) => it.value)).not.toContain('prompt');

  const start = screen.getByRole('button', { name: 'Import the file' });
  fireEvent.click(start);
  expect(request.mock.calls.some(([it]) => it.path.endsWith('/imports'))).toBe(false);

  answered = true;
  fireEvent.change(screen.getByLabelText(/Order of the date/), { target: { value: 'day_first' } });
  await waitFor(() => expect(screen.queryByText(/the day or the month/)).toBeNull());
  const asked = request.mock.calls.filter(([it]) => it.path.endsWith('/preview')).at(-1);
  expect(JSON.parse(asked?.[0].body ?? '{}').mapping.date_order).toBe('day_first');
  fireEvent.click(screen.getByRole('button', { name: 'Import the file' }));

  await screen.findByText('“sample.csv” is imported.');
  expect(screen.getByText('2 of 3')).toBeTruthy();
  expect(screen.getByText(/The line has no date: 1 line \(number 4\)/)).toBeTruthy();
  expect(screen.getByText(/“other.csv” has use on 2 days of this file too/)).toBeTruthy();
});

it('asks for a project first', () => {
  render(<UsageScreen {...props} projectId={null} />, { wrapper: MemoryRouter });
  expect(screen.getByText('No project is open')).toBeTruthy();
});
