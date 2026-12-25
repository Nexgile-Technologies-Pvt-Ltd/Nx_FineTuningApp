/** The home screen inside the real frame. The figures are those of fixtures/home/week.json. */
import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import sample from '../../../../../../fixtures/home/week.json';
import type { NxBridge } from '../../../preload/contract';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import { App } from '../../app/App';
import { saveFile } from '../../app/save-file';
import { pictureNotes } from './home-chart';
import { findingOf, type HomeSums, type HomeValue, micros } from './home-words';
import { byLine } from './HomeLines';
import { newestOnly } from './HomeSettings';

vi.mock('../../app/save-file', () => ({ saveFile: vi.fn(async () => true) }));

type Price = Schemas['PriceEntryView'];

const week = sample.value as unknown as HomeValue;

const usd = (amount: number) => ({ currency: 'USD', amount_micros: String(amount) });
const with_ = (total: Partial<HomeSums>, more: Partial<HomeValue> = {}): HomeValue => ({
  ...week,
  total: { ...week.total, ...total },
  ...more,
});

const price = (id: string, item: string, starts_on: string, path = 'direct:sample'): Price =>
  ({
    price: {
      id,
      kind: 'token',
      item,
      path,
      provider: 'sample',
      region: null,
      starts_on,
      rates: [{ input: usd(125_000), output: usd(2_000_000) }],
    },
  }) as unknown as Price;

let value: HomeValue;
let asked: string[];
let saved: unknown[];

function answer({ method, path, body }: EngineRequest): unknown {
  const url = new URL(path, 'http://engine');
  if (url.pathname.startsWith('/api/v1/core/')) {
    return {
      modules: [{ name: 'projects', title: 'Projects', source: 'real' }],
      sample_data_from: [],
    };
  }
  if (url.pathname.endsWith('/home/value')) {
    asked.push(url.search);
    return value;
  }
  if (url.pathname.endsWith('/home/value.csv')) return 'row,project\nmodel,Sample';
  if (url.pathname.endsWith('/home/settings') && method === 'PUT') {
    saved.push(JSON.parse(body ?? ''));
    return JSON.parse(body ?? '');
  }
  if (url.pathname.endsWith('/home/lines')) {
    const at = (title: string, state: string) => ({
      stage: 'train',
      title,
      state,
      reason: '',
      next_step: null,
      screen_path: null,
    });
    return {
      items: [
        {
          line_id: week.rows.find((row) => row.line_id)?.line_id,
          name: 'Sample: Claims triage',
          project_id: 'p1',
          project: 'Sample: Claims',
          now: at('Curate', 'done'),
          attention: [at('Train', 'failed'), at('Test', 'out_of_date')],
        },
        {
          line_id: 'quiet',
          name: 'Sample: Letters',
          project_id: 'p1',
          project: 'Sample: Claims',
          now: at('Connect', 'not_started'),
          attention: [],
        },
      ],
      next_cursor: null,
    };
  }
  if (url.pathname.endsWith('/pricing/prices')) {
    return {
      items: [price('a', 'sample-small', '2026-11-01'), price('b', 'sample-large', '2026-11-01')],
      next_cursor: null,
    };
  }
  if (url.pathname.endsWith('/my-rights')) return { everywhere: ['look', 'manage'], projects: [] };
  return { items: [], next_cursor: null };
}

const request: Bridge['request'] = async (one) => {
  const found = answer(one);
  const isText = typeof found === 'string';
  return {
    status: 200,
    contentType: isText ? 'text/csv' : 'application/json',
    body: isText ? found : JSON.stringify(found),
  };
};

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
  window.scrollTo = () => undefined;
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

beforeEach(() => {
  localStorage.clear();
  value = week;
  asked = [];
  saved = [];
  window.nx = { request } as unknown as NxBridge;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.nx = undefined;
});

async function open(address = '/') {
  window.location.hash = `#${address}`;
  render(<App />);
  await screen.findByRole('button', { name: /^Tokens processed/ });
}

const figure = (name: string) => screen.getByRole('button', { name: new RegExp(`^${name}`) });

/** The cells of one column, as they are read. */
function column(panel: HTMLElement, header: string): string[] {
  const table = within(panel).getByRole('grid');
  const at = within(table)
    .getAllByRole('columnheader')
    .findIndex((one) => one.textContent?.startsWith(header));
  expect(at, header).toBeGreaterThanOrEqual(0);
  return within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('gridcell')[at]?.textContent ?? '');
}

const added = (cells: string[]): number =>
  Number(
    cells
      .map((text) => Number(text.replace(/[^\d.-]/g, '')) || 0)
      .reduce((sum, one) => sum + one, 0)
      .toFixed(6),
  );

it('shows the four figures of the period, with what is missing', async () => {
  await open();
  expect(figure('Tokens processed').textContent).toContain('2.4M');
  expect(figure('Inference cost').textContent).toContain('€0.01 + $8.05');
  expect(figure('Inference cost').textContent).toContain('3 requests without a price are missing');
  expect(figure('On tuned models').textContent).toContain('88.9%');
  expect(figure('Savings').textContent).toContain('$1.76');
  expect(screen.getByText(/Time zone: Europe\/Berlin/)).toBeTruthy();
  expect(
    screen.getByText('The requests and costs below are made up. They are not results.'),
  ).toBeTruthy();
  expect(screen.getByText(/The costs are in several currencies/)).toBeTruthy();
});

it.each([
  ['Tokens processed', 'Tokens', 2_419_000],
  ['Inference cost', 'In USD', 8.05],
  ['Inference cost', 'In EUR', 0.01],
  ['Inference cost', 'No price', 3],
  ['On tuned models', 'Requests', 90],
  ['Savings', 'Saving', 1.76],
] as const)('opens the rows of "%s", and "%s" adds up to it', async (name, header, sum) => {
  await open();
  fireEvent.click(figure(name));
  const panel = await screen.findByRole('dialog', { name });
  expect(Math.abs(added(column(panel, header)) - sum)).toBeLessThan(0.011);
});

it('names the baseline, its prices and their dates', async () => {
  await open();
  expect(screen.getAllByText('sample-large').length).toBeGreaterThan(0);
  expect(screen.getByText(/\$5\.00 for 1M input tokens and \$25\.00 for 1M output/)).toBeTruthy();
  expect(
    screen.getByText(/\$4\.00 for 1M input tokens.*Price from Dec 1, 2026, read on Dec 1, 2026/),
  ).toBeTruthy();
});

it('says "no data" for a period without requests, and never 0', async () => {
  value = {
    ...with_({
      requests: 0,
      input_tokens: '0',
      output_tokens: '0',
      gpu_seconds: '0',
      paid: [],
      requests_without_price: 0,
      compared: 0,
      would_cost: null,
      did_cost: null,
      saving: null,
    }),
    paid_in_one: usd(0),
    tuned_requests: 0,
    routed_requests: 0,
    rows: [],
    notes: [],
  };
  await open();
  for (const name of ['Tokens processed', 'Inference cost', 'On tuned models', 'Savings']) {
    expect(figure(name).textContent).toBe(`${name}no dataShow the rows`);
  }
  expect(screen.getByText('No data in this period')).toBeTruthy();
});

it('calls a saving below zero a loss, in plain words', async () => {
  value = with_({ saving: usd(-2_500_000), did_cost: usd(12_305_000) });
  await open();
  expect(figure('Loss').textContent).toContain('$2.50');
  expect(figure('Loss').textContent).toContain('The baseline would have been cheaper.');
  expect(
    screen.getByText(/^Lost \$2\.50 in this week on 86 of 90 requests: “sample-large” would/),
  ).toBeTruthy();
});

it('shows one sum only with a rate, and names the rate and its day', async () => {
  value = {
    ...week,
    paid_in_one: usd(8_056_000),
    settings: {
      ...week.settings,
      currency: 'USD',
      rates: [{ currency: 'EUR', rate: '1.1', read_on: '2026-12-01' }],
    },
  };
  await open();
  expect(figure('Inference cost').textContent).toContain('$8.06');
  expect(figure('Inference cost').textContent).toContain('€0.01 + $8.05, with your rates.');
  expect(screen.getByText('1 EUR = 1.1 USD, read on Dec 1, 2026')).toBeTruthy();
});

it('asks for the period, the day and the tests that are in the address', async () => {
  await open('/?period=quarter&day=2026-12-02&tests=1');
  const first = new URLSearchParams(asked[0]);
  expect(first.get('period')).toBe('quarter');
  expect(first.get('day')).toBe('2026-12-02');
  expect(first.get('include_tests')).toBe('true');
  expect(first.get('time_zone')).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  fireEvent.change(screen.getByLabelText('Period'), { target: { value: 'week' } });
  await waitFor(() => expect(new URLSearchParams(asked.at(-1)).get('period')).toBe('week'));
  fireEvent.click(screen.getByLabelText('Include tests'));
  await waitFor(() => expect(new URLSearchParams(asked.at(-1)).get('include_tests')).toBe('false'));
  fireEvent.click(await screen.findByRole('button', { name: 'The week before' }));
  await waitFor(() =>
    expect(new URLSearchParams(asked.at(-1)).get('day')).toBe(week.period.day_before),
  );
});

it('saves the chosen baseline, and keeps the rates', async () => {
  const rates = [{ currency: 'EUR', rate: '1.1', read_on: '2026-12-01' }];
  value = { ...week, settings: { baseline: null, currency: 'USD', rates } };
  await open();
  expect(screen.getByText(/No baseline is chosen/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Choose a baseline' }));
  const dialog = await screen.findByRole('dialog', { name: 'What do you compare with?' });
  fireEvent.click(await within(dialog).findByText('sample-large'));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0]).toEqual({
    baseline: { model: 'sample-large', path: 'direct:sample' },
    currency: 'USD',
    rates,
  });
  await waitFor(() => expect(asked).toHaveLength(2));
});

it('takes a rate only with its day', async () => {
  await open();
  fireEvent.click(screen.getByRole('button', { name: 'Currency and rates' }));
  const dialog = await screen.findByRole('dialog', { name: 'Currency and rates' });
  const type = (label: RegExp, text: string) =>
    fireEvent.change(within(dialog).getAllByLabelText(label)[0] as Element, {
      target: { value: text },
    });
  type(/^Currency of the report/, 'USD');
  type(/^1 EUR in USD/, '1,1');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  expect(await within(dialog).findByText(/Write it with a point/)).toBeTruthy();
  expect(within(dialog).getByText('Enter the day of this rate.')).toBeTruthy();
  type(/^1 EUR in USD/, '1.1');
  type(/^Read on/, '2026-12-01');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0]).toEqual({
    baseline: week.settings.baseline,
    currency: 'USD',
    rates: [{ currency: 'EUR', rate: '1.1', read_on: '2026-12-01' }],
  });
});

it('shows each line with its state, what needs attention, and its part of the figures', async () => {
  await open();
  const table = await screen.findByRole('grid', { name: 'Model lines' });
  const row = (await within(table).findByText('Sample: Claims triage')).closest('[role="row"]');
  const words = row?.textContent ?? '';
  expect(words).toContain('Curate Done');
  expect(words).toContain('Train Failedand 1 more');
  expect(words).toContain('80');
  expect(words).toContain('$8.00');
  expect(words).toContain('$1.76');
  const quiet = within(table).getByText('Sample: Letters').closest('[role="row"]');
  expect(quiet?.textContent).toContain('Nothing');
  expect(quiet?.textContent).toContain('no data');
});

it('saves the table of the same period as a file', async () => {
  await open('/?period=week&day=2026-12-02');
  fireEvent.click(screen.getAllByRole('button', { name: 'Export' })[0] as Element);
  fireEvent.click(screen.getByRole('menuitem', { name: 'All rows as a table (CSV)' }));
  await waitFor(() => expect(saveFile).toHaveBeenCalled());
  const [name, file] = vi.mocked(saveFile).mock.calls[0] ?? [];
  expect(name).toBe('week-2026-11-30.csv');
  expect(file?.size).toBe('row,project\nmodel,Sample'.length);
});

it('adds up a line from its models and its GPUs', () => {
  const [found] = [...byLine(week).values()];
  expect(found?.requests).toBe(80);
  expect(micros(found?.saving)).toBe(1_760_000);
});

it('offers the price that counts today, once for each way of buying', () => {
  const entries = [
    price('old', 'm', '2026-01-01'),
    price('now', 'm', '2026-06-01'),
    price('later', 'm', '2027-01-01'),
    price('other', 'm', '2026-01-01', 'direct:other'),
  ];
  expect(newestOnly(entries, '2026-12-25').map((one) => one.price.id)).toEqual(['now', 'other']);
});

it('is careful with a saving that covers little, or hides a cost', () => {
  expect(findingOf(week)?.tone).toBe('good');
  expect(findingOf(with_({ compared: 4 }))?.tone).toBe('info');
  const hidden = { code: 'no_gpu_hours', about: 'cost', text: '', next_step: null } as const;
  expect(findingOf(with_({}, { notes: [hidden] }))?.tone).toBe('info');
  expect(findingOf(with_({ saving: null }))).toBeNull();
  expect(findingOf(with_({ saving: usd(0) }))?.finding).toMatch(/is the same as with/);
});

it('gives the picture everything it needs to stand alone', () => {
  const note = pictureNotes(week).join('\n');
  for (const part of [
    'Tokens: 2,419,000',
    'Cost: €0.01 + $8.05',
    'On tuned models: 88.9% of the requests',
    'Baseline: sample-large',
    '$4.00 in and $20.00 out for 1M tokens from Dec 1, 2026',
  ]) {
    expect(note).toContain(part);
  }
  const text = 'No hours are recorded for the GPUs.';
  const hidden = { code: 'no_gpu_hours', about: 'cost', text, next_step: null } as const;
  expect(pictureNotes(with_({}, { notes: [hidden] }))).toContain(text);
});
