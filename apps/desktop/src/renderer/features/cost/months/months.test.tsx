import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { CostScreen } from '../CostScreen';
import { MonthScreen } from './MonthScreen';
import {
  type Charge,
  chargeSum,
  fileName,
  type MonthDetails,
  monthSum,
  type Summary,
} from './words';

const usd = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });

/** Everything here is made up. */
const summary: Summary = {
  amounts: [usd(6_750_000)],
  exact_amounts: [{ exact: '6.75', currency: 'USD' }],
  entries: 3,
  corrections: 1,
  open_entries: 1,
  counted_lines: 1,
  counted_retrains: 0,
  counted_experiments: 0,
};
const charge: Charge = {
  original_month: '2026-11',
  business_unit: 'Sample Insurance',
  business_unit_code: 'BU-7',
  cost_centre: null,
  cost_centre_code: '',
  project: { id: 'p1', label: 'Sample project' },
  line: { id: 'l1', label: 'Sample line' },
  activity: 'serving',
  activity_code: '',
  entries: 2,
  corrections: 0,
  open_entries: 0,
  amount: usd(5_000_000),
  exact_amount: '5',
  currency: 'USD',
};
const rule = {
  line_counts_when: 'live_for_days' as const,
  at_least_days: 1,
  count_retrains: false,
  count_experiments: false,
};
const open: MonthDetails = {
  label: 'November 2026',
  report: {
    month: '2026-11',
    closed_at: null,
    summary,
    charges: [
      charge,
      { ...charge, business_unit: null, business_unit_code: '', line: null, project: null },
    ],
    rule,
    rule_text: 'A model line counts when it was live on at least 1 day of the month.',
    lines: [
      {
        line: { id: 'l1', label: 'Sample line' },
        project: { id: 'p1', label: 'Sample project' },
        deleted: false,
        days_live: 1,
        versions: ['v1'],
        counts: true,
        reason: 'It was live on 1 day of November 2026, with v1.',
      },
      {
        line: { id: 'l2', label: 'Sample line without a model' },
        project: { id: 'p1', label: 'Sample project' },
        deleted: false,
        days_live: 0,
        versions: [],
        counts: false,
        reason: 'It was not live in November 2026.',
      },
    ],
    runs: [
      {
        job_id: 'j1',
        line: { id: 'l1', label: 'Sample line' },
        project: { id: 'p1', label: 'Sample project' },
        first_cost_at: '2026-11-03T09:00:00Z',
        kind: 'experiment',
        version: null,
        counts: false,
        reason: 'An experiment: its model did not go live. Experiments are included.',
      },
    ],
    live_times_known: false,
  },
  comparison: [
    {
      currency: 'USD',
      ledger: '6.750000000001',
      added_late: '0',
      moved_on: '0',
      file: '6.750000000001',
      is_equal: true,
    },
  ],
  cannot_close: null,
  costs_file_sha256: 'a'.repeat(64),
  lines_file_sha256: 'b'.repeat(64),
};
const listed = {
  month: '2026-11',
  label: 'November 2026',
  closed_at: null,
  summary,
  cannot_close: null,
};
const running = {
  ...listed,
  month: '2026-12',
  label: 'December 2026',
  cannot_close: { detail: 'December 2026 is not over yet.', next_step: 'Close it later.' },
};

let answers: Record<string, unknown> = {};

function playEngine() {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const name = `${method} ${path.split('?')[0]?.replace('/api/v1/cost', '')}`;
    const body = answers[name];
    if (typeof body === 'string') return { status: 200, contentType: 'text/csv', body };
    const status = body === undefined ? 404 : 200;
    return { status, contentType: 'application/json', body: JSON.stringify(body ?? {}) };
  });
  const save = vi.fn(async () => true);
  window.nx = { request, api: {}, files: { save } } as unknown as Bridge;
  return request;
}

const show = (address: string) =>
  render(
    <MemoryRouter initialEntries={[address]}>
      <Routes>
        <Route path="/cost" element={<CostScreen />} />
        <Route
          path="/cost/months/:month"
          element={<MonthScreen params={{ month: '2026-11' }} query={new URLSearchParams()} />}
        />
      </Routes>
    </MemoryRouter>,
  );

const sent = (request: ReturnType<typeof playEngine>, method: string, path: string) =>
  request.mock.calls
    .map(([it]) => it)
    .filter((it) => it.method === method && it.path.startsWith(`/api/v1/cost${path}`));

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function openIt() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('lists the months, says which can be closed, and opens one', async () => {
  answers = {
    'GET /months': { items: [running, listed] },
    'GET /counting-rule': { rule, text: 'A model line counts when it was live.' },
    'GET /months/2026-11': open,
  };
  playEngine();
  show('/cost?view=months');
  await screen.findByText('Ready to close');
  screen.getByText('Open');
  screen.getByText('A model line counts when it was live.');
  fireEvent.click(screen.getByText('November 2026'));
  await screen.findByRole('heading', { name: 'November 2026' });
});

it('shows that the file adds up, what has no price, and closes only after a question', async () => {
  answers = { 'GET /months/2026-11': open, 'POST /months/2026-11/close': open };
  const request = playEngine();
  show('/cost/months/2026-11');
  await screen.findByText('Yes, to the last digit');
  expect(screen.getAllByText('6.750000000001 USD')).toHaveLength(2);
  screen.getByText('1 cost has no price yet and is not in the sum.');
  screen.getByText(/1 model line counts towards the price of the app/);
  fireEvent.click(screen.getByRole('button', { name: 'Close November 2026' }));
  expect(sent(request, 'POST', '/months')).toHaveLength(0);
  const question = within(await screen.findByRole('alertdialog'));
  question.getByText(/There is no way back/);
  question.getByText('1 cost still has no price.');
  fireEvent.click(question.getByRole('button', { name: 'Close November 2026' }));
  await waitFor(() => expect(sent(request, 'POST', '/months/2026-11/close')).toHaveLength(1));
});

it('says why a month cannot be closed, and never offers it for a closed one', async () => {
  const refusal = { detail: 'It is not over yet.', next_step: 'Close it on 1 December.' };
  answers = { 'GET /months/2026-11': { ...open, cannot_close: refusal } };
  playEngine();
  show('/cost/months/2026-11');
  await screen.findByRole('button', { name: /Close November 2026/ });
  screen.getByText(/It is not over yet. Close it on 1 December./);
  cleanup();
  const closed = { ...open, report: { ...open.report, closed_at: '2026-12-02T09:00:00Z' } };
  answers = { 'GET /months/2026-11': closed };
  show('/cost/months/2026-11');
  await screen.findByText(/files never change again/);
  expect(screen.queryByRole('button', { name: /Close November/ })).toBeNull();
});

it('warns when the file and the ledger differ', async () => {
  const wrong = [{ ...open.comparison[0], file: '6', is_equal: false }];
  answers = { 'GET /months/2026-11': { ...open, comparison: wrong } };
  playEngine();
  show('/cost/months/2026-11');
  await screen.findByText('No. The file and the ledger differ.');
});

it('gives each model line and each run its whole reason', async () => {
  answers = { 'GET /months/2026-11': open };
  playEngine();
  show('/cost/months/2026-11');
  fireEvent.click(await screen.findByRole('tab', { name: 'Model lines' }));
  screen.getByText('It was live on 1 day of November 2026, with v1.');
  screen.getByText('It was not live in November 2026.');
  screen.getByText('Counts');
  screen.getByText('Does not count');
  screen.getByText('The model registry is off in this version of the app.');
  fireEvent.click(screen.getByRole('tab', { name: 'Training runs' }));
  screen.getByText(/^Experiment of Sample line/);
  screen.getByText('An experiment: its model did not go live. Experiments are included.');
});

it('saves the file for one business unit, also for what is not assigned', async () => {
  answers = { 'GET /months/2026-11': open, 'GET /months/2026-11/costs.csv': 'month\r\n' };
  const request = playEngine();
  show('/cost/months/2026-11');
  await screen.findByText('Sample Insurance (BU-7)');
  fireEvent.change(screen.getByLabelText('Business unit'), { target: { value: '=' } });
  await waitFor(() => expect(screen.queryByText('Sample Insurance (BU-7)')).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: 'Save the costs you chose (CSV)' }));
  await waitFor(() => expect(sent(request, 'GET', '/months/2026-11/costs.csv')).toHaveLength(1));
  expect(sent(request, 'GET', '/months/2026-11/costs.csv')[0]?.path).toMatch(/\?business_unit=$/);
});

it('sends only the codes that changed', async () => {
  answers = {
    'GET /months': { items: [listed] },
    'GET /counting-rule': { rule, text: 'The rule.' },
    'GET /codes': {
      items: [
        { kind: 'business_unit', value: 'Sample Insurance', code: 'BU-7' },
        { kind: 'cost_centre', value: '', code: '' },
        { kind: 'activity', value: 'serving', code: '' },
      ],
    },
    'POST /codes': {},
  };
  const request = playEngine();
  show('/cost?view=months');
  fireEvent.click(await screen.findByRole('button', { name: 'Change your codes' }));
  fireEvent.change(await screen.findByLabelText(/^Not assigned/), { target: { value: '9999' } });
  screen.getByLabelText(/^Answering requests/);
  fireEvent.click(screen.getByRole('button', { name: 'Save the codes' }));
  await waitFor(() => expect(sent(request, 'POST', '/codes')).toHaveLength(1));
  const body = sent(request, 'POST', '/codes')[0]?.body;
  expect(JSON.parse(String(body))).toEqual({ kind: 'cost_centre', value: '', code: '9999' });
});

it('changes the rule, and asks for a number of days that a month has', async () => {
  answers = {
    'GET /months': { items: [listed] },
    'GET /counting-rule': { rule, text: 'The rule.' },
    'POST /counting-rule': { rule, text: 'The rule.' },
  };
  const request = playEngine();
  show('/cost?view=months');
  fireEvent.click(await screen.findByRole('button', { name: 'Change the rule' }));
  fireEvent.change(await screen.findByLabelText('At least'), { target: { value: '40' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the rule' }));
  await screen.findByText('Enter a whole number from 1 to 28.');
  fireEvent.change(screen.getByLabelText('At least'), { target: { value: '5' } });
  fireEvent.click(screen.getByLabelText('Count each retrain too'));
  fireEvent.click(screen.getByRole('button', { name: 'Save the rule' }));
  await waitFor(() => expect(sent(request, 'POST', '/counting-rule')).toHaveLength(1));
  expect(JSON.parse(String(sent(request, 'POST', '/counting-rule')[0]?.body))).toEqual({
    ...rule,
    at_least_days: 5,
    count_retrains: true,
  });
});

it('tells free from unknown, and names a file of an open month', () => {
  expect(monthSum({ ...summary, amounts: [] })).toBe('No price yet');
  expect(monthSum({ ...summary, amounts: [], open_entries: 0 })).toBe('Free');
  expect(monthSum({ ...summary, amounts: [], entries: 0, corrections: 0 })).toBe('No costs');
  expect(chargeSum({ ...charge, amount: null, exact_amount: null })).toBe('No price yet');
  expect(chargeSum({ ...charge, amount: null, exact_amount: '0' })).toBe('Free');
  expect(fileName('Costs', '2026-11', true)).toBe('Costs 2026-11.csv');
  expect(fileName('Costs', '2026-11', false, { cost_centre: '' })).toBe(
    'Costs 2026-11 not assigned not closed.csv',
  );
  expect(fileName('Costs', '2026-11', true, { business_unit: 'A/B: c' })).toBe(
    'Costs 2026-11 A B  c.csv',
  );
});
