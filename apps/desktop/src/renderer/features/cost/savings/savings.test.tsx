import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { CostScreen } from '../CostScreen';
import { SavingScreen } from './SavingScreen';
import {
  digitsFor,
  exact,
  result,
  type Saving,
  type SavingDetails,
  type SavingsMonth,
  spanOf,
  usualMonth,
} from './words';

const usd = (units: number) => ({
  amount_micros: String(Math.round(units * 1_000_000)),
  currency: 'USD',
});

/** Everything here is made up. */
const deductions = (idle: number, lost: number | null): Saving['deductions'] => [
  { kind: 'training', amount: usd(100), detail: 'The part of this month, spread over 12 months.' },
  { kind: 'examples', amount: usd(0), detail: 'No example was made.' },
  { kind: 'evaluation', amount: usd(0), detail: 'Nothing was evaluated.' },
  { kind: 'idle_gpus', amount: usd(idle), detail: 'Hours in which the GPU waited.' },
  { kind: 'failed_answers', amount: usd(20), detail: '3 requests failed.' },
  {
    kind: 'lost_cache',
    amount: lost === null ? null : usd(lost),
    detail: lost === null ? 'The model server does not report it.' : 'Less came from the cache.',
  },
];
const winner: Saving = {
  line: { id: 'l1', label: 'Sample claims' },
  project: { id: 'p1', label: 'Sample project' },
  state: 'reported',
  reason: 'The model before was made-up/old-model.',
  next_step: '',
  requests: 1200,
  old_cost: usd(800),
  answers_cost: usd(300),
  gross: usd(500),
  deductions: deductions(50, 30),
  net: usd(300),
  is_at_most: false,
  caveats: [],
};
const loser: Saving = {
  ...winner,
  line: { id: 'l2', label: 'Sample fraud' },
  old_cost: usd(100),
  answers_cost: usd(60),
  gross: usd(40),
  deductions: deductions(120, null),
  net: usd(-200),
  is_at_most: true,
  caveats: [
    { text: 'The model server does not report tokens from the cache.', real_saving: 'lower' },
  ],
};
const unknown: Saving = {
  ...winner,
  line: { id: 'l3', label: 'Sample letters' },
  state: 'no_baseline',
  reason: 'This model line has no cost baseline.',
  next_step: 'Freeze the cost of the model before in the fit check.',
  old_cost: null,
  answers_cost: null,
  gross: null,
  deductions: [],
  net: null,
};
const month: SavingsMonth = {
  month: '2026-11',
  label: 'November 2026',
  is_over: true,
  spread_months: 12,
  lines: [loser, unknown, winner],
  sums: [
    {
      lines: 2,
      old_cost: usd(900),
      answers_cost: usd(360),
      gross: usd(540),
      deductions: deductions(170, 30).map((it) =>
        it.kind === 'training' ? { ...it, amount: usd(200) } : it,
      ),
      net: usd(100),
      is_at_most: true,
    },
  ],
  method: [{ name: 'Training', text: 'Spread over 12 months.' }],
};
const details: SavingDetails = {
  month: '2026-11',
  label: 'November 2026',
  is_over: true,
  spread_months: 12,
  saving: winner,
  counted_from: '2026-11-02',
  baseline: {
    number: 1,
    model: 'made-up/old-model',
    path: 'Example API',
    frozen_at: '2026-10-01T09:00:00Z',
    input_per_million: usd(2),
    cached_input_per_million: null,
    output_per_million: usd(8),
    source_url: null,
    read_on: '2026-10-01',
  },
  days: [
    {
      day: '2026-11-02',
      requests: 1200,
      input_tokens: '1000000',
      output_tokens: '200000',
      cached_tokens: null,
      cached_before: '400000',
      old_cost: usd(800),
      answers_cost: usd(300),
      idle_gpus: usd(50),
      failed_answers: usd(20),
      lost_cache: null,
    },
  ],
  made: [
    {
      kind: 'training',
      paid_in: '2026-10',
      paid_in_label: 'October 2026',
      total: usd(1200),
      part: usd(100),
      number: 2,
      later: usd(1000),
    },
  ],
};
const months = {
  items: ['2026-12', '2026-11', '2026-10'].map((it) => ({
    month: it,
    label: `Month ${it}`,
    closed_at: null,
    summary: {},
  })),
};

let answers: Record<string, unknown> = {};
const asked: string[] = [];

beforeAll(() => {
  // jsdom has no dialogs
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  const request: Bridge['request'] = async ({ method, path, body }) => {
    asked.push(`${method} ${path}${body ? ` ${body}` : ''}`);
    const found = answers[path.split('?')[0] ?? ''];
    return found === undefined
      ? {
          status: 404,
          body: JSON.stringify({ code: 'test.none', message: path, next_step: '' }),
          contentType: 'application/json',
        }
      : { status: 200, body: JSON.stringify(found), contentType: 'application/json' };
  };
  window.nx = { request, api: {}, files: {} } as unknown as Bridge;
});

afterEach(() => {
  cleanup();
  asked.length = 0;
  answers = {};
  vi.useRealTimers();
});

const show = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/cost" element={<CostScreen />} />
        <Route
          path="/cost/savings/:month/:line"
          element={
            <SavingScreen
              params={{ month: '2026-11', line: 'l1' }}
              query={new URLSearchParams()}
              projectId={null}
            />
          }
        />
      </Routes>
    </MemoryRouter>,
  );

const listed = () => {
  answers = {
    '/api/v1/cost/months': months,
    '/api/v1/cost/savings/2026-11': month,
    '/api/v1/cost/savings/2026-11/lines/l1': details,
    '/api/v1/cost/entries': { items: [], next_cursor: null },
    '/api/v1/cost/savings/2026-11/lines/l1/failed': { items: [], next_cursor: null },
  };
};

it('says what was saved in words, and "at most" when a cost is missing', () => {
  expect(result(winner, 2)).toBe('Saved $300.00');
  expect(result(loser, 2)).toBe('Lost $200.00 or more');
  expect(result({ ...winner, is_at_most: true }, 2)).toBe('Saved at most $300.00');
  expect(result({ ...winner, net: usd(0) }, 2)).toBe('Saved nothing');
  expect(result(unknown, 2)).toBe('No saving is reported');
});

it('gives amounts that belong together the same digits, and never turns "not known" into zero', () => {
  expect(digitsFor([usd(12.5), null])).toBe(2);
  expect(digitsFor([usd(12.5), usd(0.004)])).toBe(6);
  expect(exact(usd(0.004), 6)).toBe('$0.004000');
  expect(exact(null, 2)).toBe('Not available');
});

it('starts with the newest month that is over', () => {
  expect(usualMonth(months.items, new Date('2026-12-25T00:00:00Z'))).toBe('2026-11');
  expect(usualMonth([{ month: '2026-12' }], new Date('2026-12-25T00:00:00Z'))).toBe('2026-12');
  expect(spanOf('2026-12')).toEqual({
    start: '2026-12-01T00:00:00.000Z',
    end: '2027-01-01T00:00:00.000Z',
  });
});

it('lists the loss first, and a line without a baseline has no number', async () => {
  listed();
  show('/cost?view=savings&month=2026-11');
  const table = await screen.findByRole('grid', { name: 'Net savings in November 2026' });
  const rows = within(table).getAllByRole('row').slice(1);
  expect(rows[0]?.textContent).toContain('Sample fraud');
  expect(rows[0]?.textContent).toContain('Loss');
  expect(rows[0]?.textContent).toContain('-$200.00');
  expect(rows[1]?.textContent).toContain('No baseline');
  expect(rows[1]?.textContent).toContain('No number');
  expect(rows[1]?.textContent).not.toContain('$0.00');
  expect(rows[2]?.textContent).toContain('$300.00');
  screen.getByRole('heading', {
    name: 'Saved at most $100.00 in November 2026, after all costs of 2 model lines',
  });
});

it('changes over how many months training is spread', async () => {
  listed();
  answers['/api/v1/cost/spread'] = { months: 24 };
  show('/cost?view=savings&month=2026-11');
  fireEvent.click(await screen.findByRole('button', { name: 'Change how training is spread' }));
  const field = screen.getByLabelText(/^Months/);
  fireEvent.change(field, { target: { value: '61' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the number of months' }));
  await screen.findByText('Enter a whole number from 1 to 60.');
  fireEvent.change(field, { target: { value: '24' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the number of months' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(asked).toContain('POST /api/v1/cost/spread {"months":24}');
  expect(asked.filter((it) => it === 'GET /api/v1/cost/savings/2026-11')).toHaveLength(2);
});

it('says what appears here when a month has nothing', async () => {
  listed();
  answers['/api/v1/cost/savings/2026-11'] = { ...month, lines: [], sums: [] };
  show('/cost?view=savings&month=2026-11');
  await screen.findByText('No savings in November 2026');
  expect(screen.queryByRole('button', { name: /^Save the/ })).toBeNull();
});

it('opens the rows behind each line of the statement', async () => {
  listed();
  show('/cost/savings/2026-11/l1');
  const statement = await screen.findByRole('grid', { name: 'Statement' });
  screen.getByRole('heading', { name: 'Saved $300.00 after all costs' });
  const open = (name: string) => {
    const row = within(statement).getByText(name).closest('[role="row"]');
    if (!row) throw new Error(`no row ${name}`);
    fireEvent.keyDown(row, { key: 'Enter' });
  };

  open('Training');
  const parts = await screen.findByRole('grid', { name: 'Parts of this month' });
  expect(parts.textContent).toContain('October 2026');
  expect(parts.textContent).toContain('2 of 12');
  expect(document.activeElement?.textContent).toBe('What training cost');
  const wanted = (text: string) =>
    waitFor(() => expect(asked.some((it) => decodeURIComponent(it).includes(text))).toBe(true));
  // from the month in which it was paid
  await wanted('activity=training&start=2026-10-01T00:00:00.000Z&end=2026-12-01T00:00:00.000Z');

  open('GPUs that waited');
  await screen.findByRole('heading', { name: 'GPU time that waited' });
  await wanted('idle=true');

  open('Failed answers and repeats');
  await screen.findByRole('heading', { name: 'Requests that failed or broke off' });
  await wanted('/lines/l1/failed');

  open('Lost prompt cache');
  await screen.findByRole('heading', { name: 'The prompt cache of each day' });
  const days = screen.getByRole('grid', { name: 'Days' });
  expect(days.textContent).toContain('Not reported');
  expect(days.textContent).toContain('Not available');

  open('Making training examples');
  await screen.findByText('Nothing was paid for this');
});

it('reports no saving without a baseline, and leads to where it is frozen', async () => {
  listed();
  answers['/api/v1/cost/savings/2026-11/lines/l1'] = {
    ...details,
    saving: { ...unknown, line: winner.line },
    baseline: null,
    days: [],
  };
  show('/cost/savings/2026-11/l1');
  await screen.findByText('No saving is reported');
  expect(screen.queryByRole('grid', { name: 'Statement' })).toBeNull();
  expect(screen.getByRole('link', { name: 'Open the baseline' }).getAttribute('href')).toBe(
    '/fit?project=p1&line=l1&part=watch',
  );
});

it('says beside the number that the real one is lower', async () => {
  listed();
  answers['/api/v1/cost/savings/2026-11/lines/l1'] = { ...details, saving: loser };
  show('/cost/savings/2026-11/l1');
  await screen.findByText('The real net saving is lower.');
  screen.getByRole('heading', { name: 'Lost $200.00 or more after all costs' });
  expect(screen.getByRole('grid', { name: 'Statement' }).textContent).toContain('Not available');
});
